from __future__ import annotations

import asyncio
import json

import httpx
from core_ai.providers.anthropic import AnthropicProvider
from core_ai.types import Message

_TOOLS = [{"name": "ping", "description": "p", "parameters": {"type": "object", "properties": {}}}]


def _sse(*events: dict) -> str:
    return "".join(f"data: {json.dumps(event)}\n\n" for event in events)


_TOOL_REPLY = _sse(
    {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "plan"}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig"}},
    {"type": "content_block_start", "index": 1, "content_block": {"type": "redacted_thinking", "data": "secret"}},
    {"type": "content_block_start", "index": 2, "content_block": {"type": "tool_use", "id": "t1", "name": "ping"}},
)


def _exchange(edit=lambda history: history, tools=_TOOLS) -> list:
    """Run one tool turn, then return the assistant blocks sent back on the next request."""
    requests: list[dict] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, text=_TOOL_REPLY, headers={"content-type": "text/event-stream"})

    provider = AnthropicProvider("key", transport=httpx.MockTransport(handle))

    async def run() -> None:
        history = [Message(role="system", content="s"), Message(role="user", content="go")]
        state = None
        async for event in provider.stream("m", history, _TOOLS):
            state = event.provider_state or state
        call = {"id": "t1", "type": "function", "function": {"name": "ping", "arguments": "{}"}}
        reply = Message(role="assistant", content="", tool_calls=[call])
        reply.provider_state = {**state, "assistant_signature": reply.assistant_signature()}
        history += [reply, Message(role="tool", content="pong", tool_call_id="t1")]
        async for _ in provider.stream("m", edit(history), tools):
            pass

    asyncio.run(run())
    return next(item["content"] for item in requests[-1]["messages"] if item["role"] == "assistant")


def test_thinking_blocks_return_ahead_of_the_tool_call() -> None:
    assert _exchange() == [
        {"type": "thinking", "thinking": "plan", "signature": "sig"},
        {"type": "redacted_thinking", "data": "secret"},
        {"type": "tool_use", "id": "t1", "name": "ping", "input": {}},
    ]


def test_thinking_is_dropped_once_anything_before_it_changes() -> None:
    def new_system(history):
        return [Message(role="system", content="changed"), *history[1:]]

    def new_task(history):
        return [history[0], Message(role="user", content="summary"), *history[2:]]

    for blocks in (_exchange(new_system), _exchange(new_task), _exchange(tools=[])):
        assert [block["type"] for block in blocks] == ["tool_use"]
