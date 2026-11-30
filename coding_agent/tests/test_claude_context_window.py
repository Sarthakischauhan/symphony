"""A Claude turn reports how full the context window is, and the TUI shows it."""

import asyncio

import httpx

from core_ai import ModelRegistry, get_model
from core_ai.providers.anthropic import AnthropicProvider
from core_harness import CoreHarness, HarnessConfig

from coding_agent.tui.chrome.footer import footer_segments
from coding_agent.tui.runtime.state import UiRunState

MODEL = "claude-sonnet-5"
# Anthropic splits a message's usage: the prompt in message_start, the output in message_delta.
STREAM = "".join(
    f"data: {line}\n\n"
    for line in (
        '{"type":"message_start","message":{"usage":{"input_tokens":12,'
        '"cache_read_input_tokens":4000,"cache_creation_input_tokens":300,"output_tokens":1}}}',
        '{"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}',
        '{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"ok"}}',
        '{"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":9}}',
    )
)
PROMPT_TOKENS = 12 + 4000 + 300


def _claude_harness() -> CoreHarness:
    provider = AnthropicProvider(
        api_key="test",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, text=STREAM)),
    )
    registry = ModelRegistry()
    registry.register("anthropic", provider)
    return CoreHarness(registry=registry, model_id=f"anthropic:{MODEL}", system_prompt="system", config=HarnessConfig())


def test_a_claude_turn_reports_its_context_window_and_the_footer_shows_it() -> None:
    harness = _claude_harness()
    asyncio.run(harness.run("hi"))
    catalog_limit = get_model("anthropic", MODEL).context_limit
    assert catalog_limit
    assert harness.state.context_limit(harness.model_id) == catalog_limit

    state = UiRunState(model_id=harness.model_id)
    for event in harness.sink.events:
        if event.event_type == "usage":
            state.update_usage(event.payload)
        elif event.event_type == "context":
            state.update_context(event.payload)
    assert state.metrics.context_limit == catalog_limit
    assert state.metrics.tokens_used == PROMPT_TOKENS
    label, count, _ = footer_segments(state, hint="")
    assert count == f"{PROMPT_TOKENS:,}/{catalog_limit:,}"
    assert label == f"{round(PROMPT_TOKENS / catalog_limit * 100)}% context"
