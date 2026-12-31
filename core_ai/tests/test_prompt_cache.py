"""What each provider needs in a request so it can serve the start of a conversation from its cache."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from core_ai.models.pricing import turn_cost
from core_ai.models.types import ModelPrice
from core_ai.providers.affinity import session_headers
from core_ai.providers.anthropic import AnthropicProvider, message_usage
from core_ai.providers.openai import OpenAIProvider
from core_ai.providers.openrouter import OpenRouterProvider
from core_ai.types import Message, ModelSettings

EPHEMERAL = {"type": "ephemeral"}
TOOLS = [{"name": "read", "description": "Read", "parameters": {"type": "object", "properties": {}}}]
CHAT = [
    Message(role="system", content="Rules"),
    Message(role="user", content="Hi"),
    Message(role="assistant", content="", tool_calls=[
        {"id": "c1", "type": "function", "function": {"name": "read", "arguments": "{}"}}]),
    Message(role="tool", tool_call_id="c1", content="text"),
]


def _sent(provider_type: Any, model: str, messages: list[Message], body: str = "data: [DONE]\n\n",
          **options: Any) -> tuple[list[dict[str, Any]], list[Any]]:
    requests: list[dict[str, Any]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, text=body)

    async def collect() -> list[Any]:
        provider = provider_type(api_key="k", transport=httpx.MockTransport(handler), **options.pop("made", {}))
        events = [event async for event in provider.stream(model, messages, TOOLS, **options)]
        await provider.aclose()
        return events

    return requests, asyncio.run(collect())


def test_a_session_is_named_to_the_providers_that_route_by_it() -> None:
    named = {model: session_headers(model, "chat-1") for model in ("grok:a", "openrouter:b/c", "vercel:d/e")}
    assert [list(headers) for headers in named.values()] == [
        ["x-grok-conv-id"], ["x-session-id"], ["x-session-affinity"]]
    values = {value for headers in named.values() for value in headers.values()}
    assert len(values) == 1 and "chat-1" not in values.pop()
    assert session_headers("grok:a", "chat-2") != named["grok:a"]
    assert session_headers("anthropic:a", "chat-1") == session_headers("grok:a", "") == {}


def test_openai_gets_its_reasoning_back_with_the_tool_result() -> None:
    call = {"type": "function_call", "id": "fc_1", "call_id": "c1", "name": "read", "arguments": "{}"}
    output = [{"type": "reasoning", "id": "rs_1", "encrypted_content": "secret", "summary": []}, call]
    done = {"type": "response.completed", "response": {"output": output, "usage": {"input_tokens": 9}}}
    requests, events = _sent(OpenAIProvider, "gpt-5.6", CHAT[:2], f"data: {json.dumps(done)}\n\n")
    assert requests[0]["include"] == ["reasoning.encrypted_content"] and "store" not in requests[0]
    state = next(event.provider_state for event in events if event.type == "provider_state")
    asked = CHAT[2].model_copy()
    asked.provider_state = {**state, "assistant_signature": asked.assistant_signature()}
    later, _ = _sent(OpenAIProvider, "gpt-5.6", [*CHAT[:2], asked, CHAT[3]])
    assert later[0]["input"][: len(requests[0]["input"])] == requests[0]["input"]
    assert later[0]["input"][len(requests[0]["input"]):][:2] == output
    assert later[0]["prompt_cache_key"] == requests[0]["prompt_cache_key"]


def test_an_openai_compatible_address_is_not_asked_for_reasoning() -> None:
    requests, _ = _sent(OpenAIProvider, "gpt-5.6", CHAT, made={"base_url": "https://proxy.example/v1"})
    assert "include" not in requests[0]


def test_anthropic_marks_the_end_of_the_conversation_everywhere() -> None:
    official, _ = _sent(AnthropicProvider, "claude-opus-5-6", CHAT)
    assert official[0]["cache_control"] == EPHEMERAL
    assert "cache_control" not in json.dumps(official[0]["messages"])
    other, _ = _sent(AnthropicProvider, "claude-opus-5-6", CHAT, made={"base_url": "https://proxy.example"},
                     settings=ModelSettings(cache_ttl="1h"))
    assert "cache_control" not in other[0]
    assert other[0]["messages"][-1]["content"][-1]["cache_control"] == {**EPHEMERAL, "ttl": "1h"}
    assert "cache_control" not in json.dumps(other[0]["messages"][:-1])


def test_qwen_on_openrouter_gets_markers_and_others_do_not() -> None:
    qwen, _ = _sent(OpenRouterProvider, "qwen/qwen3-max", CHAT)
    marked = [i for i, message in enumerate(qwen[0]["messages"]) if "cache_control" in json.dumps(message)]
    assert marked == [0, 3]
    assert qwen[0]["messages"][0]["content"] == [{"type": "text", "text": "Rules", "cache_control": EPHEMERAL}]
    gpt, _ = _sent(OpenRouterProvider, "openai/gpt-5.6", CHAT)
    assert "cache_control" not in json.dumps(gpt[0])


def test_an_hour_long_cache_write_costs_twice_the_input(monkeypatch: pytest.MonkeyPatch) -> None:
    price = ModelPrice(input=4.0, output=20.0, cache_read=0.2, cache_write=5.0)
    monkeypatch.setattr("core_ai.models.pricing.model_price", lambda _: price)
    event = message_usage({"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 1_000_000,
                           "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 1_000_000}})
    cost = turn_cost("anthropic:claude", input_tokens=event.prompt_tokens, output_tokens=0,
                     cache_write_tokens=event.cache_write_tokens, cache_write_1h_tokens=event.cache_write_1h_tokens)
    assert cost == pytest.approx(8.0)


def test_a_retry_keeps_its_own_headers_when_another_run_shares_the_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str]] = []
    second = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        said = json.loads(request.content)["messages"][0]["content"]
        seen.append((said, request.headers["x-session-id"]))
        first_try = len([one for one in seen if one[0] == "one"]) == 1
        if said == "one" and first_try:
            return httpx.Response(429, headers={"retry-after": "0"}, json={"error": {"message": "busy"}})
        return httpx.Response(200, text="data: [DONE]\n\n")

    real_sleep = asyncio.sleep

    async def wait(_: float) -> None:
        await second.wait()

    monkeypatch.setattr("core_ai.providers.http.asyncio.sleep", wait)

    async def ask(provider: OpenRouterProvider, said: str) -> None:
        async for _ in provider.stream("openai/gpt-5.6", [Message(role="user", content=said)],
                                       extra_headers={"x-session-id": said}):
            pass

    async def both() -> None:
        provider = OpenRouterProvider(api_key="k", transport=httpx.MockTransport(handler))
        one = asyncio.create_task(ask(provider, "one"))
        while not seen:
            await real_sleep(0)
        await ask(provider, "two")
        second.set()
        await one
        await provider.aclose()

    asyncio.run(both())
    assert len(seen) == 3 and all(said == header for said, header in seen)
