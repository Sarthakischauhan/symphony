import asyncio
import json

import httpx
import pytest
from core_ai.providers.gemini import GeminiProvider
from core_ai.types import Message, StreamEvent


def _sse(*events: str) -> str:
    return "\n\n".join(f"data: {event}" for event in events) + "\n\n"


def test_gemini_streams_reasoning_text_tools_and_usage() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/models/gemini-3.8-flash:streamGenerateContent")
        assert request.url.params["alt"] == "sse"
        assert request.headers["x-goog-api-key"] == "test"
        payload = json.loads(request.content)
        assert payload["systemInstruction"]["parts"][0]["text"] == "Be brief"
        assert payload["generationConfig"]["maxOutputTokens"] == 900
        assert payload["generationConfig"]["thinkingConfig"] == {
            "includeThoughts": True,
            "thinkingLevel": "low",
        }
        assert payload["tools"][0]["functionDeclarations"][0]["name"] == "read_file"
        body = _sse(
            '{"candidates":[{"content":{"parts":[{"text":"Checking","thought":true}]}}]}',
            '{"candidates":[{"content":{"parts":[{"text":"Done"},{"functionCall":{"name":"read_file","args":{"path":"a.py"}},"thoughtSignature":"sig-1"}]},"finishReason":"STOP"}],"usageMetadata":{"promptTokenCount":9,"candidatesTokenCount":4,"thoughtsTokenCount":2,"totalTokenCount":15}}',
        )
        return httpx.Response(200, text=body)

    async def collect() -> list[StreamEvent]:
        provider = GeminiProvider(api_key="test", transport=httpx.MockTransport(handler))
        return [
            event
            async for event in provider.stream(
                "models/gemini-3.8-flash",
                [
                    Message(role="system", content="Be brief"),
                    Message(role="user", content="Read a.py"),
                ],
                tools=[{"name": "read_file", "description": "Read a file", "parameters": {"type": "object"}}],
                max_output_tokens=900,
                reasoning_effort="low",
            )
        ]

    events = asyncio.run(collect())
    assert [event.type for event in events] == [
        "reasoning_delta",
        "text_delta",
        "toolcall_start",
        "toolcall_delta",
        "usage",
        "done",
    ]
    assert events[0].delta == "Checking"
    assert events[1].delta == "Done"
    assert events[2].tool_name == "read_file"
    assert events[2].tool_call_metadata == {"thought_signature": "sig-1"}
    assert events[3].delta == '{"path":"a.py"}'
    assert events[4].total_tokens == 15
    assert (events[4].completion_tokens, events[4].reasoning_tokens) == (6, 2)
    assert events[4].prompt_tokens + events[4].completion_tokens == events[4].total_tokens


def test_gemini_tool_call_ids_stay_unique_across_requests() -> None:
    body = _sse(
        '{"candidates":[{"content":{"parts":['
        '{"functionCall":{"name":"bash","args":{"command":"ls"}}},'
        '{"functionCall":{"name":"read_file","args":{"path":"a"},"id":"given"}},'
        '{"functionCall":{"name":"read_file","args":{"path":"b"},"id":"given"}}]}}]}'
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=body)

    async def ids() -> list[str]:
        provider = GeminiProvider(api_key="test", transport=httpx.MockTransport(handler))
        return [
            str(event.tool_call_id)
            async for event in provider.stream("models/gemini-3.8-flash", [Message(role="user", content="go")])
            if event.type == "toolcall_start"
        ]

    first, second = asyncio.run(ids()), asyncio.run(ids())
    assert first[1] == "given"
    assert len(set(first)) == 3
    assert first[0] != second[0]


def test_gemini_rate_limit_retries_using_retry_after_header() -> None:
    requests = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        if requests == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(
            200,
            text=_sse('{"candidates":[{"content":{"parts":[{"text":"Done"}]},"finishReason":"STOP"}]}'),
        )

    async def collect() -> list[StreamEvent]:
        provider = GeminiProvider(api_key="test", transport=httpx.MockTransport(handler))
        return [
            event
            async for event in provider.stream(
                "gemini-3.8-flash", [Message(role="user", content="Do it")]
            )
        ]

    events = asyncio.run(collect())
    assert requests == 2
    assert [event.type for event in events] == ["retry", "text_delta", "done"]
    assert events[1].delta == "Done"


def test_gemini_retries_retryable_in_stream_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = 0

    async def no_sleep(_delay: float) -> None:
        return None

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        if requests == 1:
            return httpx.Response(
                200,
                text=_sse(
                    '{"error":{"code":503,"status":"UNAVAILABLE","message":"Try again"}}'
                ),
            )
        return httpx.Response(
            200,
            text=_sse('{"candidates":[{"content":{"parts":[{"text":"Done"}]},"finishReason":"STOP"}]}'),
        )

    monkeypatch.setattr("core_ai.providers.http.asyncio.sleep", no_sleep)

    async def collect() -> list[StreamEvent]:
        provider = GeminiProvider(api_key="test", transport=httpx.MockTransport(handler))
        return [
            event
            async for event in provider.stream(
                "gemini-3.8-flash", [Message(role="user", content="Do it")]
            )
        ]

    events = asyncio.run(collect())

    assert requests == 2
    assert [event.type for event in events] == ["retry", "text_delta", "done"]
    assert events[0].retry_reason == "stream_error"
    assert events[1].delta == "Done"


def test_gemini_does_not_retry_terminal_in_stream_error() -> None:
    requests = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(
            200,
            text=_sse(
                '{"error":{"code":400,"status":"INVALID_ARGUMENT","message":"Bad request"}}'
            ),
        )

    async def collect() -> None:
        provider = GeminiProvider(api_key="test", transport=httpx.MockTransport(handler))
        async for _event in provider.stream(
            "gemini-3.8-flash", [Message(role="user", content="Do it")]
        ):
            pass

    with pytest.raises(RuntimeError, match="Bad request"):
        asyncio.run(collect())
    assert requests == 1


def test_gemini_surfaces_terminal_http_error_message() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "error": {
                    "code": 400,
                    "message": "Function call is missing a thought_signature",
                    "status": "INVALID_ARGUMENT",
                }
            },
        )

    async def collect() -> None:
        provider = GeminiProvider(api_key="test", transport=httpx.MockTransport(handler))
        async for _event in provider.stream(
            "gemini-3.8-flash", [Message(role="user", content="Do it")]
        ):
            pass

    with pytest.raises(
        httpx.HTTPStatusError,
        match="Function call is missing a thought_signature",
    ):
        asyncio.run(collect())


def test_gemini_translates_tool_history() -> None:
    captured: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            text=_sse('{"candidates":[{"content":{"parts":[{"text":"ok"}]}}]}'),
        )

    async def collect() -> None:
        provider = GeminiProvider(api_key="test", transport=httpx.MockTransport(handler))
        async for _event in provider.stream(
            "gemini-3.8-flash",
            [
                Message(role="user", content="edit it"),
                Message(
                    role="assistant",
                    content="",
                    tool_calls=[
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "read_file", "arguments": '{"path":"a.py"}'},
                        }
                    ],
                    tool_call_metadata={
                        "call_1": {"thought_signature": "signed-thought"}
                    },
                ),
                Message(role="tool", content="print(1)", tool_call_id="call_1"),
            ],
        ):
            pass

    asyncio.run(collect())
    contents = captured["payload"]["contents"]  # type: ignore[index]
    assert contents[1]["role"] == "model"
    assert contents[1]["parts"][0]["functionCall"]["name"] == "read_file"
    assert contents[1]["parts"][0]["thoughtSignature"] == "signed-thought"
    assert contents[2]["role"] == "user"
    assert contents[2]["parts"][0]["functionResponse"]["name"] == "read_file"
    assert contents[2]["parts"][0]["functionResponse"]["response"]["result"] == "print(1)"


def test_gemini_attaches_tool_images_next_to_function_response() -> None:
    captured: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            text=_sse('{"candidates":[{"content":{"parts":[{"text":"ok"}]}}]}'),
        )

    async def collect() -> None:
        provider = GeminiProvider(api_key="test", transport=httpx.MockTransport(handler))
        async for _event in provider.stream(
            "gemini-3.8-flash",
            [
                Message(role="user", content="look"),
                Message(
                    role="assistant",
                    content="",
                    tool_calls=[
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "read_file", "arguments": '{"path":"shot.gif"}'},
                        }
                    ],
                ),
                Message(
                    role="tool",
                    tool_call_id="call_1",
                    content=[
                        {"type": "text", "text": "Read image shot.gif"},
                        {"type": "image", "media_type": "image/gif", "data": "aaa", "filename": "shot.gif"},
                    ],
                ),
            ],
        ):
            pass

    asyncio.run(collect())
    parts = captured["payload"]["contents"][2]["parts"]  # type: ignore[index]
    assert parts[0]["functionResponse"]["response"]["result"] == "Read image shot.gif"
    assert "aaa" not in parts[0]["functionResponse"]["response"]["result"]
    assert parts[1] == {"inlineData": {"mimeType": "image/gif", "data": "aaa"}}


def test_gemini_sends_inline_image_parts() -> None:
    captured: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            text=_sse('{"candidates":[{"content":{"parts":[{"text":"cat"}]}}]}'),
        )

    async def collect() -> None:
        provider = GeminiProvider(api_key="test", transport=httpx.MockTransport(handler))
        async for _event in provider.stream(
            "gemini-3.8-flash",
            [
                Message(
                    role="user",
                    content=[
                        {"type": "text", "text": "what is this?"},
                        {"type": "image", "media_type": "image/png", "data": "aaa", "filename": "shot.png"},
                    ],
                )
            ],
        ):
            pass

    asyncio.run(collect())
    parts = captured["payload"]["contents"][0]["parts"]  # type: ignore[index]
    assert parts == [
        {"text": "what is this?"},
        {"inlineData": {"mimeType": "image/png", "data": "aaa"}},
    ]


def test_gemini_generate_image_uses_generate_content() -> None:
    captured: dict[str, object] = {}
    png = "iVBORw0KGgo="

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "here"},
                                {"inlineData": {"mimeType": "image/png", "data": png}},
                            ]
                        }
                    }
                ]
            },
        )

    async def run() -> tuple[bytes, str]:
        provider = GeminiProvider(api_key="test", transport=httpx.MockTransport(handler))
        return await provider.generate_image("gemini-3.8-flash", "a cat icon")

    payload, media_type = asyncio.run(run())
    assert str(captured["path"]).endswith("/models/gemini-3.8-flash:generateContent")
    body = captured["payload"]
    assert body["generationConfig"]["responseModalities"] == ["TEXT", "IMAGE"]
    assert body["contents"][0]["parts"][0]["text"] == "a cat icon"
    assert media_type == "image/png"
    assert payload == __import__("base64").b64decode(png)


def test_gemini_inlines_schema_refs() -> None:
    captured: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, text=_sse('{"candidates":[{"content":{"parts":[{"text":"ok"}]}}]}'))

    schema = {
        "$defs": {"Kind": {"type": "string", "enum": ["html", "csv"]}},
        "type": "object",
        "properties": {"kind": {"$ref": "#/$defs/Kind", "description": "html or csv."}},
        "required": ["kind"],
        "additionalProperties": False,
    }

    async def collect() -> None:
        provider = GeminiProvider(api_key="test", transport=httpx.MockTransport(handler))
        async for _event in provider.stream(
            "gemini-3.8-flash",
            [Message(role="user", content="save")],
            tools=[{"name": "save_artifact", "description": "Save", "parameters": schema}],
        ):
            pass

    asyncio.run(collect())
    sent = json.dumps(captured["payload"])
    assert "$ref" not in sent and "$defs" not in sent
    parameters = captured["payload"]["tools"][0]["functionDeclarations"][0]["parameters"]  # type: ignore[index]
    assert parameters["properties"]["kind"]["enum"] == ["html", "csv"]
    assert parameters["properties"]["kind"]["description"] == "html or csv."


def test_gemini_sends_open_object_arguments_as_json_strings() -> None:
    captured: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, text=_sse('{"candidates":[{"content":{"parts":[{"text":"ok"}]}}]}'))

    schema = {
        "type": "object",
        "properties": {
            "arguments": {"type": "object", "additionalProperties": True, "description": "Tool arguments."},
            "activity": {"type": "object", "properties": {"verb": {"type": "string"}}},
            "rows": {"type": "array", "items": {"type": "object"}},
        },
    }

    async def collect() -> None:
        provider = GeminiProvider(api_key="test", transport=httpx.MockTransport(handler))
        async for _event in provider.stream(
            "gemini-3.8-flash",
            [Message(role="user", content="go")],
            tools=[{"name": "mcp", "description": "Call", "parameters": schema}],
        ):
            pass

    asyncio.run(collect())
    parameters = captured["payload"]["tools"][0]["functionDeclarations"][0]["parameters"]  # type: ignore[index]
    assert parameters["type"] == "object"
    assert parameters["properties"]["arguments"] == {
        "type": "string", "description": "Tool arguments. A JSON object, encoded as a string.",
    }
    assert parameters["properties"]["activity"]["properties"]["verb"] == {"type": "string"}
    assert parameters["properties"]["rows"]["items"]["type"] == "string"


def _generation_config(model: str, effort: str | None) -> dict:
    captured: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, text=_sse('{"candidates":[{"content":{"parts":[{"text":"ok"}]}}]}'))

    async def collect() -> None:
        provider = GeminiProvider(api_key="test", transport=httpx.MockTransport(handler))
        async for _event in provider.stream(
            model, [Message(role="user", content="hi")], reasoning_effort=effort
        ):
            pass

    asyncio.run(collect())
    config = captured["payload"].get("generationConfig")  # type: ignore[union-attr]
    return config if isinstance(config, dict) else {}


def test_gemini_includes_thoughts_when_effort_is_unset() -> None:
    assert _generation_config("gemini-4-argon", None) == {
        "thinkingConfig": {"includeThoughts": True}
    }


def test_gemini_omits_unsupported_thinking_level() -> None:
    assert _generation_config("gemini-4-argon", "off") == {
        "thinkingConfig": {"includeThoughts": True}
    }


def test_gemini_skips_thinking_config_for_unknown_model() -> None:
    assert "thinkingConfig" not in _generation_config("not-a-gemini-model", "high")
