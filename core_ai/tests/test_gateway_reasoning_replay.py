from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from core_ai.providers.openai import OpenAIProvider
from core_ai.providers.openrouter import OpenRouterProvider
from core_ai.providers.vercel import VercelProvider
from core_ai.types import Message, StreamEvent

MODEL = "deepseek/deepseek-v4.1-flash-1214"
CALLS = [{"id": "c1", "type": "function", "function": {"name": "read", "arguments": "{}"}}]


def _stream(provider_class: type[OpenAIProvider], deltas: list[dict[str, Any]]) -> list[StreamEvent]:
    body = "\n\n".join(
        [*(f"data: {json.dumps({'choices': [{'index': 0, 'delta': delta}]})}" for delta in deltas), "data: [DONE]"]
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=body)

    async def collect() -> list[StreamEvent]:
        provider = provider_class(api_key="key", transport=httpx.MockTransport(handler))
        return [event async for event in provider._stream_chat(MODEL, [Message(role="user", content="Hi")])]

    return asyncio.run(collect())


def _state(events: list[StreamEvent]) -> dict[str, Any] | None:
    return next((event.provider_state for event in events if event.type == "provider_state"), None)


def _answer(state: dict[str, Any]) -> Message:
    message = Message(role="assistant", content="", tool_calls=CALLS)
    message.provider_state = {**state, "assistant_signature": message.assistant_signature()}
    return message


def _sent(provider: OpenAIProvider, model: str, message: Message) -> dict[str, Any]:
    history = [Message(role="user", content="Hi"), message, Message(role="tool", content="ok", tool_call_id="c1")]
    return provider._chat_payload(model, history)["messages"][1]


@pytest.mark.parametrize("provider_class", [VercelProvider, OpenRouterProvider])
def test_reasoning_goes_back_to_the_model_that_wrote_it(provider_class: type[OpenAIProvider]) -> None:
    events = _stream(
        provider_class,
        [
            {"reasoning": "Check ", "reasoning_details": [{"type": "reasoning.text", "text": "Check ", "index": 0}]},
            {"reasoning": "it.", "reasoning_details": [{"type": "reasoning.text", "text": "it.", "index": 0}]},
            {"reasoning_details": [{"type": "reasoning.text", "text": None, "signature": "sig", "index": 0}]},
            {"content": "Done"},
        ],
    )
    details = [{"type": "reasoning.text", "text": "Check it.", "signature": "sig", "index": 0}]
    state = _state(events)
    assert state is not None and state["reasoning_details"] == details
    assert events[-1].type == "done"

    provider = provider_class(api_key="key")
    message = _answer(state)
    assert _sent(provider, MODEL, message)["reasoning_details"] == details
    assert "reasoning_details" not in _sent(provider, "openai/gpt-6.1-terra", message)
    edited = message.model_copy(update={"content": "Edited"})
    assert "reasoning_details" not in _sent(provider, MODEL, edited)


def test_encrypted_reasoning_and_separate_blocks_are_kept_as_received() -> None:
    details = [
        {"type": "reasoning.summary", "summary": "Plan", "index": 0},
        {"type": "reasoning.encrypted", "data": "aaa", "index": 0},
        {"type": "reasoning.encrypted", "data": "bbb", "index": 0},
        {"type": "reasoning.text", "text": "One", "index": 1},
        {"type": "reasoning.text", "text": "Two", "index": 2},
    ]
    state = _state(_stream(VercelProvider, [{"reasoning_details": [detail]} for detail in details]))
    assert state is not None and state["reasoning_details"] == details


def test_no_state_without_reasoning_or_outside_gateways() -> None:
    detail = {"type": "reasoning.text", "text": "Hm", "index": 0}
    assert _state(_stream(VercelProvider, [{"content": "Hi"}])) is None
    assert _state(_stream(OpenAIProvider, [{"reasoning_details": [detail]}])) is None
