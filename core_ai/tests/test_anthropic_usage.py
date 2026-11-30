"""Anthropic stream usage: one event per message, from message_start and message_delta."""

import asyncio

import httpx

from core_ai.providers.anthropic import AnthropicProvider
from core_ai.types import Message, StreamEvent


def _sse(*events: str) -> str:
    return "\n\n".join(f"data: {event}" for event in events) + "\n\n"


def test_anthropic_null_counts_in_message_delta_keep_the_message_start_counts() -> None:
    body = _sse(
        '{"type":"message_start","message":{"usage":{"input_tokens":10,"cache_read_input_tokens":500,"cache_creation_input_tokens":20,"output_tokens":1}}}',
        '{"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}',
        '{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Hi"}}',
        '{"type":"message_delta","usage":{"input_tokens":null,"cache_read_input_tokens":null,"cache_creation_input_tokens":null,"output_tokens":33}}',
    )

    async def collect() -> list[StreamEvent]:
        provider = AnthropicProvider(api_key="test", transport=httpx.MockTransport(lambda request: httpx.Response(200, text=body)))
        return [event async for event in provider.stream("claude-sonnet-5", [Message(role="user", content="hi")])]

    [usage] = [event for event in asyncio.run(collect()) if event.type == "usage"]
    assert (usage.prompt_tokens, usage.completion_tokens) == (530, 33)
