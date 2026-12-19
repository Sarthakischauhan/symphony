from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List

import pytest
from core_ai.types import Message, StreamEvent

from core_harness import (
    CLEARED_TOOL_RESULT_MARK,
    ContextBudget,
    ContextHeap,
    ContextHeapAddon,
    ControlPlaneEventType,
    CoreHarness,
    HarnessConfig,
    HarnessState,
    KeepSystemRecentCompactor,
    OffloadPolicy,
    Tool,
    estimate_prompt_tokens,
    offload_tool_results,
)


def _history(sizes: List[int]) -> List[Message]:
    messages = [Message(role="system", content="system"), Message(role="user", content="task")]
    for index, size in enumerate(sizes):
        call = {"id": f"c{index}", "type": "function",
                "function": {"name": "read_file", "arguments": json.dumps({"path": f"f{index}.py"})}}
        messages.append(Message(role="assistant", content="", tool_calls=[call]))
        messages.append(Message(role="tool", content=f"{index}:" + "x" * size, tool_call_id=f"c{index}"))
    return messages


def _offload(messages: List[Message], heap: ContextHeap, policy: OffloadPolicy, limit: int = 10_000):
    return offload_tool_results(messages, heap, policy, context_limit=limit,
                                tokens_used=estimate_prompt_tokens(messages), scope="a", turn=3)


def test_policy_trigger_target_batch_and_ceiling() -> None:
    policy = OffloadPolicy(ratio=0.4, target_ratio=0.15)
    assert (policy.trigger(200_000), policy.target(200_000), policy.min_batch(200_000)) == (80_000, 30_000, 25_000)
    capped = OffloadPolicy(ratio=0.4, target_ratio=0.15, ceiling_tokens=128_000)
    assert (capped.trigger(1_000_000), capped.target(1_000_000), capped.min_batch(1_000_000)) == (128_000, 48_000,
                                                                                                  40_000)
    assert capped.trigger(200_000) == 80_000
    assert OffloadPolicy(ratio=None).trigger(200_000) is None
    assert policy.trigger(None) is None


@pytest.mark.parametrize("kwargs", [{"ratio": 0}, {"ratio": 0.2, "target_ratio": 0.3}, {"keep_recent": -1},
                                    {"min_chars": 0}, {"ceiling_tokens": 0}])
def test_policy_rejects_invalid_settings(kwargs: Dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        OffloadPolicy(**kwargs)


def test_config_rejects_target_above_trigger() -> None:
    with pytest.raises(ValueError):
        HarnessConfig(context_offload_ratio=0.2, context_offload_target_ratio=0.3)


def test_below_trigger_does_nothing() -> None:
    heap = ContextHeap()
    assert _offload(_history([4_000]), heap, OffloadPolicy(ratio=0.4, target_ratio=0.1)) is None
    assert heap.entries == ()


def test_offloads_oldest_first_down_to_target_and_keeps_recent() -> None:
    heap = ContextHeap()
    messages = _history([8_000] * 6)
    policy = OffloadPolicy(ratio=0.4, target_ratio=0.15, keep_recent=2, min_chars=100)
    result = _offload(messages, heap, policy)

    assert result is not None
    stubbed = [m for m in result.messages if m.role == "tool" and str(m.content).startswith(CLEARED_TOOL_RESULT_MARK)]
    assert [m.tool_call_id for m in stubbed] == ["c0", "c1", "c2", "c3"]
    assert result.tokens_after <= policy.target(10_000) or len(stubbed) == 4
    assert result.messages[-1] is messages[-1] and result.messages[-3] is messages[-3]
    assert result.freed_tokens > 0
    assert [entry.kind for entry in result.entries] == ["offload"] * 4
    assert result.entries[0].text == messages[3].content
    assert result.entries[0].ref == "read_file path=f0.py"
    assert "h1 · read_file path=f0.py · 8,002 chars" in str(stubbed[0].content)
    assert estimate_prompt_tokens(result.messages) == result.tokens_after


def test_stops_once_under_target() -> None:
    heap = ContextHeap()
    messages = _history([8_000] * 6)
    result = _offload(messages, heap, OffloadPolicy(ratio=0.4, target_ratio=0.3, keep_recent=0))
    assert result is not None and len(result.entries) == 5
    assert result.tokens_after <= OffloadPolicy(ratio=0.4, target_ratio=0.3).target(10_000)
    assert result.messages[-1] is messages[-1]


def test_skips_small_non_text_and_stubbed_results() -> None:
    heap = ContextHeap()
    messages = _history([8_000, 8_000, 8_000, 8_000, 8_000])
    messages[5] = messages[5].model_copy(update={"content": f"{CLEARED_TOOL_RESULT_MARK} h9 · x]"})
    messages[7] = messages[7].model_copy(update={"content": [{"type": "text", "text": "y" * 8_000}]})
    result = _offload(messages, heap, OffloadPolicy(ratio=0.4, target_ratio=0.05, keep_recent=0, min_chars=1_000))
    assert result is not None
    assert [entry.text[:2] for entry in result.entries] == ["0:", "3:", "4:"]


def test_small_batch_is_skipped_without_touching_the_heap() -> None:
    heap = ContextHeap()
    messages = _history([300] * 10 + [9_000])
    policy = OffloadPolicy(ratio=0.4, target_ratio=0.05, keep_recent=1, min_chars=100)
    assert _offload(messages, heap, policy) is None
    assert heap.entries == ()


def test_repeat_offload_reuses_heap_entry() -> None:
    heap = ContextHeap()
    first = heap.offload("same output", scope="a", turn=1)
    assert heap.offload("same output", scope="a", turn=2) is first
    assert len(heap.entries) == 1
    assert heap.archive([Message(role="tool", content="same output", tool_call_id="x")], scope="a", turn=3) == []


def test_state_offloads_emits_event_and_falls_back_when_exhausted() -> None:
    state = HarnessState(compactor=KeepSystemRecentCompactor(), heap=ContextHeap(), heap_scope="a",
                         context_budget=ContextBudget(ratio=0.8),
                         offload_policy=OffloadPolicy(ratio=0.4, target_ratio=0.15, keep_recent=1, min_chars=100))
    events: List[tuple[str, Dict[str, Any]]] = []

    async def emit(name: str, payload: Dict[str, Any]) -> None:
        events.append((name, payload))

    async def run() -> None:
        big = _history([8_000] * 6)
        result = await state.maybe_offload(big, turn=2, context_limit=10_000,
                                           tokens_used=estimate_prompt_tokens(big), emit=emit)
        assert result is not None and not state.offload_exhausted
        small = _history([50] * 200)
        assert await state.maybe_offload(small, turn=3, context_limit=10_000,
                                         tokens_used=estimate_prompt_tokens(small), emit=emit) is None

    asyncio.run(run())
    name, payload = events[0]
    assert name == ControlPlaneEventType.CONTEXT_OFFLOADED.value == "context_offloaded"
    assert payload["offloaded"] == len(payload["heap_ids"]) > 0 and payload["threshold"] == 4_000
    assert payload["tokens_after"] < payload["tokens_before"]
    assert state.offload_exhausted
    assert state.compact_threshold(10_000) == 4_000
    state.offload_exhausted = False
    assert state.compact_threshold(10_000) == 8_000
    state.context_budget = ContextBudget(ratio=None)
    state.offload_exhausted = True
    assert state.compact_threshold(10_000) is None


def test_state_without_heap_never_offloads() -> None:
    state = HarnessState(offload_policy=OffloadPolicy())

    async def emit(name: str, payload: Dict[str, Any]) -> None:
        raise AssertionError(name)

    assert asyncio.run(state.maybe_offload(_history([8_000] * 6), turn=1, context_limit=10_000,
                                           tokens_used=9_000, emit=emit)) is None
    assert not state.offload_exhausted


class ToolLoopRegistry:
    def __init__(self, turns: int) -> None:
        self.turns, self.calls = turns, []

    async def stream(self, model_id: str, messages: list[Message], tools: list[dict[str, Any]]):
        del model_id, tools
        self.calls.append(list(messages))
        step = len(self.calls)
        if step <= self.turns:
            yield StreamEvent(type="toolcall_start", content_index=0, tool_call_id=f"t{step}", tool_name="dump")
            yield StreamEvent(type="toolcall_delta", content_index=0, delta="{}")
        else:
            yield StreamEvent(type="text_delta", delta="done")
        prompt = estimate_prompt_tokens(messages)
        yield StreamEvent(type="usage", prompt_tokens=prompt, completion_tokens=1, total_tokens=prompt + 1)
        yield StreamEvent(type="done")


def dump() -> str:
    return "line of build output\n" * 400


def test_harness_offloads_instead_of_summarizing() -> None:
    registry, heap = ToolLoopRegistry(turns=12), ContextHeap()
    harness = CoreHarness(
        registry=registry,  # type: ignore[arg-type]
        model_id="fake:test", system_prompt="system",
        config=HarnessConfig(max_turns=None, context_limits={"fake:test": 20_000}, context_compact_ratio=0.8,
                             context_offload_ratio=0.4, context_offload_target_ratio=0.15,
                             context_offload_keep_recent=2, compaction_keep_recent_tools=2),
        tools=[Tool(dump)],
        addons=[ContextHeapAddon(heap)],
    )
    harness.state.compactor = KeepSystemRecentCompactor(keep_recent_tools=2)
    result = asyncio.run(harness.run("build it"))

    assert result.output_text == "done"
    kinds = [event.event_type for event in harness.sink.events]
    assert "context_offloaded" in kinds and "compaction_started" not in kinds
    last = registry.calls[-1]
    stubs = [m for m in last if m.role == "tool" and str(m.content).startswith(CLEARED_TOOL_RESULT_MARK)]
    assert stubs and all(heap.get(str(m.content).split()[3]) is not None for m in stubs)
    assert max(estimate_prompt_tokens(call) for call in registry.calls) < 0.6 * 20_000
