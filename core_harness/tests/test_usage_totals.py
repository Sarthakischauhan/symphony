from __future__ import annotations

import asyncio

from core_ai.models.pricing import turn_cost
from core_ai.types import StreamEvent

from core_harness import CoreHarness, HarnessConfig, Tool

_MODEL = "anthropic:claude-sonnet-4-6"


class Registry:
    def __init__(self) -> None:
        self.calls = 0

    async def stream(self, model_id, messages, tools, **options):
        self.calls += 1
        if self.calls == 1:
            yield StreamEvent(type="toolcall_start", tool_call_id="1", tool_name="ping")
        else:
            yield StreamEvent(type="text_delta", delta="ok")
        yield StreamEvent(type="usage", prompt_tokens=100, cache_read_tokens=60, cache_write_tokens=20,
                          completion_tokens=10, total_tokens=110)
        yield StreamEvent(type="done")


def test_run_usage_adds_up_cache_tokens_and_cost() -> None:
    def ping() -> str:
        return "pong"

    harness = CoreHarness(registry=Registry(), model_id=_MODEL, system_prompt="s", config=HarnessConfig(),
                          tools=[Tool(ping)])

    usage = asyncio.run(harness.run("go")).usage

    one = turn_cost(_MODEL, input_tokens=100, output_tokens=10, cache_read_tokens=60, cache_write_tokens=20)
    assert (usage.prompt_tokens, usage.cache_read_tokens, usage.cache_write_tokens) == (200, 120, 40)
    assert one > 0 and usage.cost_usd == 2 * one
