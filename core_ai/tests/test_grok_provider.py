import asyncio
import json

import httpx
import pytest
from core_ai.models import ModelInfo, register_model, unregister_model
from core_ai.providers.grok import GrokProvider
from core_ai.types import Message, StreamEvent


def test_grok_refreshes_rejected_oauth_bearer_once() -> None:
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        token = request.headers["authorization"].removeprefix("Bearer ")
        calls.append(token)
        if token == "stale":
            return httpx.Response(
                403,
                json={
                    "error": {
                        "message": (
                            "Invalid or expired credentials (auth_kind=bearer, "
                            "x_xai_token_auth=xai-grok-cli, upstream=PermissionDenied, "
                            "reason=no auth context)"
                        )
                    }
                },
            )
        body = "\n\n".join(
            (
                'data: {"choices":[{"index":0,"delta":{"content":"ok"}}]}',
                "data: [DONE]",
            )
        )
        return httpx.Response(200, text=body)

    def refresh(_provider: object) -> dict[str, str]:
        return {"api_key": "fresh"}

    async def collect() -> list[StreamEvent]:
        provider = GrokProvider(
            api_key="stale",
            transport=httpx.MockTransport(handler),
            credential_refresher=refresh,
        )
        return [
            event
            async for event in provider.stream(
                "grok-4.6", [Message(role="user", content="Hi")]
            )
        ]

    events = asyncio.run(collect())
    assert calls == ["stale", "fresh"]
    assert events[0].delta == "ok"


def test_grok_does_not_retry_auth_failure_without_a_new_token() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            403,
            json={"error": {"message": "Invalid or expired credentials (reason=no auth context)"}},
        )

    async def collect() -> None:
        provider = GrokProvider(
            api_key="stale",
            transport=httpx.MockTransport(handler),
            credential_refresher=lambda _provider: {"api_key": "stale"},
        )
        async for _event in provider.stream("grok-4.6", [Message(role="user", content="Hi")]):
            pass

    with pytest.raises(RuntimeError, match="no auth context"):
        asyncio.run(collect())
    assert calls == 1


def test_grok_uses_chat_completions_stream() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        payload = json.loads(request.content)
        assert payload["model"] == "grok-4.6"
        assert payload["reasoning_effort"] == "high"
        assert payload["max_completion_tokens"] == 900
        body = "\n\n".join(
            f"data: {event}"
            for event in (
                '{"choices":[{"index":0,"delta":{"content":"Done"}}]}',
                "[DONE]",
            )
        )
        return httpx.Response(200, text=body)

    async def collect() -> list[StreamEvent]:
        provider = GrokProvider(api_key="test", transport=httpx.MockTransport(handler))
        return [
            event
            async for event in provider.stream(
                "grok-4.6",
                [Message(role="user", content="Inspect it")],
                max_output_tokens=900,
                reasoning_effort="high",
            )
        ]

    events = asyncio.run(collect())
    assert events[0].delta == "Done"
    assert events[-1].type == "done"


@pytest.mark.parametrize(("completion", "total", "billed"), [(20, 30, 20), (20, 42, 32), (0, 22, 12), (20, 530, 20)])
def test_grok_counts_top_level_reasoning_in_the_output_once(completion: int, total: int, billed: int) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        body = "\n\n".join(
            (
                'data: {"choices":[{"index":0,"delta":{"reasoning_content":"Think"}}]}',
                f'data: {{"usage":{{"prompt_tokens":10,"completion_tokens":{completion},"reasoning_tokens":12,"total_tokens":{total}}}}}',
                "data: [DONE]",
            )
        )
        return httpx.Response(200, text=body)

    async def collect() -> list[StreamEvent]:
        provider = GrokProvider(api_key="test", transport=httpx.MockTransport(handler))
        return [
            event
            async for event in provider.stream(
                "grok-4.6", [Message(role="user", content="Hi")]
            )
        ]

    events = asyncio.run(collect())
    assert events[0].type == "reasoning_delta"
    assert events[0].delta == "Think"
    usage = next(event for event in events if event.type == "usage")
    assert (usage.completion_tokens, usage.reasoning_tokens, usage.total_tokens) == (billed, 12, total)


def test_grok_skips_reasoning_effort_for_non_reasoning_models() -> None:
    register_model(
        ModelInfo(id="grok-fast", provider="grok", api="chat_completions", reasoning=False)
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert "reasoning_effort" not in payload
        body = "\n\n".join(
            (
                'data: {"choices":[{"index":0,"delta":{"content":"Hi"}}]}',
                "data: [DONE]",
            )
        )
        return httpx.Response(200, text=body)

    async def collect() -> list[StreamEvent]:
        provider = GrokProvider(api_key="test", transport=httpx.MockTransport(handler))
        try:
            return [
                event
                async for event in provider.stream(
                    "grok-fast",
                    [Message(role="user", content="Hi")],
                    reasoning_effort="high",
                )
            ]
        finally:
            unregister_model("grok", "grok-fast")

    events = asyncio.run(collect())
    assert events[0].delta == "Hi"
    assert events[-1].type == "done"


def test_grok_sends_conversation_header() -> None:
    captured: dict[str, str] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["conversation"] = request.headers["x-grok-conv-id"]
        return httpx.Response(
            200,
            text="\n\n".join(
                (
                    'data: {"choices":[{"index":0,"delta":{"content":"Hi"}}]}',
                    "data: [DONE]",
                )
            ),
        )

    async def collect() -> None:
        provider = GrokProvider(api_key="test", transport=httpx.MockTransport(handler))
        async for _event in provider.stream(
            "grok-4.6",
            [Message(role="user", content="Hi")],
            extra_headers={"x-grok-conv-id": "session-123"},
        ):
            pass

    asyncio.run(collect())
    assert captured["conversation"] == "session-123"


def test_grok_automatic_affinity_tracks_opening_user_message() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text="data: [DONE]\n\n")

    async def collect() -> None:
        provider = GrokProvider(api_key="test", transport=httpx.MockTransport(handler))
        opening = Message(role="user", content="private opening")
        for messages in (
            [opening],
            [opening, Message(role="assistant", content="answer"), Message(role="user", content="next")],
            [Message(role="user", content="different")],
        ):
            async for _ in provider.stream("grok-4.6", messages):
                pass
        await provider.aclose()

    asyncio.run(collect())
    ids = [request.headers["x-grok-conv-id"] for request in requests]
    assert ids[0] == ids[1] != ids[2]
    assert "private opening" not in ids[0]
    assert all("prompt_cache_key" not in json.loads(request.content) for request in requests)


@pytest.mark.parametrize("provider_header", [True, False])
def test_grok_preserves_explicit_affinity_header_case_insensitively(provider_header: bool) -> None:
    captured: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.headers["x-grok-conv-id"])
        return httpx.Response(200, text="data: [DONE]\n\n")

    async def collect() -> None:
        headers = {"X-Grok-Conv-Id": "explicit-session"}
        provider = GrokProvider(api_key="test", transport=httpx.MockTransport(handler),
                                extra_headers=headers if provider_header else None)
        async for _ in provider.stream("grok-4.6", [Message(role="user", content="Hi")],
                                       extra_headers=None if provider_header else headers):
            pass
        await provider.aclose()

    asyncio.run(collect())
    assert captured == ["explicit-session"]


def test_grok_unknown_models_use_chat_completions() -> None:
    assert GrokProvider._uses_chat_completions("grok-future") is True
    assert GrokProvider._is_reasoning_model("grok-future") is True
