from __future__ import annotations

import asyncio

import httpx
import pytest
from core_ai.types import StreamEvent

from core_harness import CoreHarness, HarnessConfig, HarnessLimitExceeded, SubagentAddon, Tool

_PRICED = "anthropic:claude-sonnet-4-6"


class Registry:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.models: list[str] = []

    async def stream(self, model_id, messages, tools):
        self.models.append(model_id)
        if self.error and model_id == _PRICED:
            raise self.error
        if len(self.models) == 1 or self.error is None:
            yield StreamEvent(type="text_delta", delta="working")
        if self.error is None:
            yield StreamEvent(type="toolcall_start", tool_call_id=str(len(self.models)), tool_name="ping")
        else:
            yield StreamEvent(type="text_delta", delta="ok")
        yield StreamEvent(type="usage", prompt_tokens=1_000_000, completion_tokens=1, total_tokens=1_000_001)
        yield StreamEvent(type="done")


def _harness(registry: Registry, **config) -> CoreHarness:
    return CoreHarness(registry=registry, model_id=_PRICED, system_prompt="s",
                       config=HarnessConfig(context_compact_ratio=None, **config),
                       tools=[Tool(lambda: "pong", name="ping")])


def test_cost_limit_stops_the_run_and_keeps_partial_work() -> None:
    registry = Registry()

    with pytest.raises(HarnessLimitExceeded) as caught:
        asyncio.run(_harness(registry, max_cost_usd=1.0).run("go"))

    assert caught.value.limit == "max_cost_usd" and len(registry.models) == 1
    partial = caught.value.result
    assert partial.output_text == "working" and partial.usage.cost_usd > 1.0 and partial.stop_reason == "limit"


def test_an_unavailable_model_falls_back_for_that_run_only() -> None:
    registry = Registry(httpx.ConnectError("down"))
    harness = _harness(registry, fallback_model_id="openai:backup")

    result = asyncio.run(harness.run("go"))

    assert registry.models == [_PRICED, "openai:backup"] and result.output_text.endswith("ok")
    assert harness.model_id == _PRICED


def test_other_errors_do_not_fall_back() -> None:
    registry = Registry(RuntimeError("invalid request"))

    with pytest.raises(RuntimeError, match="invalid request"):
        asyncio.run(_harness(registry, fallback_model_id="openai:backup").run("go"))
    assert registry.models == [_PRICED]


def test_the_failed_attempts_usage_is_not_carried_into_the_fallback() -> None:
    class FailsAfterUsage:
        async def stream(self, model_id, messages, tools):
            yield StreamEvent(type="usage", prompt_tokens=1000, completion_tokens=1, total_tokens=1001)
            if model_id == _PRICED:
                raise httpx.ConnectError("down")
            yield StreamEvent(type="text_delta", delta="ok")
            yield StreamEvent(type="done")

    result = asyncio.run(_harness(FailsAfterUsage(), fallback_model_id="openai:backup").run("go"))

    assert result.usage.total_tokens == 1001 and result.usage.cost_usd == 0


class Delegating:
    """The parent spawns one child; only the child's turns cost anything."""

    def __init__(self) -> None:
        self.child_turns = 0

    async def stream(self, model_id, messages, tools):
        if messages[0].content == "s" and messages[-1].role == "user":
            yield StreamEvent(type="toolcall_start", tool_call_id="spawn", tool_name="spawn_agent")
            yield StreamEvent(type="toolcall_arguments", tool_call_id="spawn", delta='{"prompt": "work"}')
        elif messages[0].content != "s":
            self.child_turns += 1
            yield StreamEvent(type="toolcall_start", tool_call_id=f"c{self.child_turns}", tool_name="ping")
            yield StreamEvent(type="usage", prompt_tokens=1_000_000, completion_tokens=1, total_tokens=1_000_001)
        else:
            yield StreamEvent(type="text_delta", delta="done")
        yield StreamEvent(type="done")


@pytest.mark.parametrize("limit", [{"max_cost_usd": 1.0}, {"max_tokens": 500_000}])
def test_a_subagents_spend_counts_against_the_parents_limit(limit) -> None:
    registry = Delegating()
    harness = CoreHarness(registry=registry, model_id=_PRICED, system_prompt="s",
                          config=HarnessConfig(context_compact_ratio=None, **limit),
                          tools=[Tool(lambda: "pong", name="ping")], addons=[SubagentAddon()])

    with pytest.raises(HarnessLimitExceeded) as caught:
        asyncio.run(harness.run("go"))

    assert caught.value.limit == next(iter(limit)) and registry.child_turns == 1
