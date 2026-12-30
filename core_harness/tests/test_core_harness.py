import asyncio
import json
import os
from pathlib import Path
from typing import Any, Optional

import httpx
import pytest
from core_ai.providers.openai import OpenAIProvider
from core_ai.registry import ModelRegistry
from core_ai.types import Message, StreamEvent
from core_harness.context import message_size_breakdown

from core_harness import (
    CLEARED_TOOL_RESULT_MARK,
    COMPACTED_CONTEXT_MARK,
    CompactionAddon,
    ControlPlaneEventType,
    CoreHarness,
    EventSink,
    HarnessCancelled,
    HarnessConfig,
    HarnessState,
    KeepSystemRecentCompactor,
    Tool,
    bound_tool_result,
    build_context_report,
    estimate_prompt_tokens,
    normalize_tool_protocol,
    plan_keep_drop,
)

TERMINAL_RUN_TYPES = {"run_completed", "run_cancelled", "run_limit_exceeded", "run_failed"}


def _last_terminal(events):
    for event in reversed(events):
        if event.event_type in TERMINAL_RUN_TYPES:
            return event
    raise AssertionError("no terminal run event")


def get_weather(city: str, sink: EventSink) -> str:
    assert isinstance(sink, EventSink)
    return f"It is sunny in {city}."


def call_tool_a() -> str:
    """Mark that tool A ran in the multi-tool loop."""
    return "tool_a_ok"


def call_tool_b() -> str:
    """Mark that tool B ran in the multi-tool loop."""
    return "tool_b_ok"


def large_tool_result() -> str:
    return "START-" + ("x" * 200) + "-END"


class LargeToolRegistry:
    def __init__(self) -> None:
        self.calls: list[list[Message]] = []

    async def stream(self, model_id: str, messages: list[Message], tools: list[dict[str, Any]]):
        del model_id, tools
        self.calls.append(list(messages))
        if len(self.calls) == 1:
            yield StreamEvent(
                type="toolcall_start",
                content_index=0,
                tool_call_id="call-large",
                tool_name="large_tool_result",
            )
            yield StreamEvent(type="toolcall_delta", content_index=0, delta="{}")
            yield StreamEvent(type="usage", prompt_tokens=1, completion_tokens=1, total_tokens=2)
            yield StreamEvent(type="done", content_index=0)
            return
        yield StreamEvent(type="text_delta", content_index=0, delta="done")
        yield StreamEvent(type="usage", prompt_tokens=1, completion_tokens=1, total_tokens=2)
        yield StreamEvent(type="done", content_index=0)


class FakeRegistry:
    def __init__(self, *, emit_usage: bool = True, prompt_tokens: int = 10) -> None:
        self.calls: list[dict[str, Any]] = []
        self.emit_usage = emit_usage
        self.prompt_tokens = prompt_tokens

    async def stream(
        self,
        model_id: str,
        messages: list[Message],
        tools: list[dict[str, Any]],
    ):
        self.calls.append(
            {
                "model_id": model_id,
                "messages": messages,
                "tools": tools,
            }
        )

        if len(self.calls) == 1:
            yield StreamEvent(
                type="toolcall_start",
                content_index=0,
                tool_call_id="call-weather",
                tool_name="get_weather",
                tool_call_metadata={"thought_signature": "signed-thought"},
            )
            yield StreamEvent(
                type="toolcall_delta",
                content_index=0,
                delta='{"city": "San Francisco"}',
            )
            if self.emit_usage:
                yield StreamEvent(
                    type="usage",
                    prompt_tokens=self.prompt_tokens,
                    completion_tokens=2,
                    total_tokens=self.prompt_tokens + 2,
                )
            yield StreamEvent(type="done", content_index=0)
            return

        yield StreamEvent(
            type="text_delta",
            content_index=0,
            delta="It is sunny in San Francisco.",
        )
        if self.emit_usage:
            yield StreamEvent(
                type="usage",
                prompt_tokens=self.prompt_tokens + 10,
                completion_tokens=6,
                total_tokens=self.prompt_tokens + 16,
            )
        yield StreamEvent(type="done", content_index=0)


class TwoToolLoopRegistry:

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def stream(
        self,
        model_id: str,
        messages: list[Message],
        tools: list[dict[str, Any]],
    ):
        self.calls.append(
            {
                "model_id": model_id,
                "messages": list(messages),
                "tools": tools,
            }
        )
        tool_names = {tool["name"] for tool in tools}
        assert tool_names == {"call_tool_a", "call_tool_b"}

        completed = {
            message.tool_call_id
            for message in messages
            if message.role == "tool" and message.tool_call_id
        }

        if "call-a" not in completed:
            yield StreamEvent(
                type="toolcall_start",
                content_index=0,
                tool_call_id="call-a",
                tool_name="call_tool_a",
            )
            yield StreamEvent(
                type="toolcall_delta",
                content_index=0,
                delta="{}",
            )
            yield StreamEvent(
                type="usage",
                prompt_tokens=12,
                completion_tokens=3,
                total_tokens=15,
            )
            yield StreamEvent(type="done", content_index=0)
            return

        if "call-b" not in completed:
            yield StreamEvent(
                type="toolcall_start",
                content_index=0,
                tool_call_id="call-b",
                tool_name="call_tool_b",
            )
            yield StreamEvent(
                type="toolcall_delta",
                content_index=0,
                delta="{}",
            )
            yield StreamEvent(
                type="usage",
                prompt_tokens=18,
                completion_tokens=3,
                total_tokens=21,
            )
            yield StreamEvent(type="done", content_index=0)
            return

        yield StreamEvent(type="text_delta", content_index=0, delta="15")
        yield StreamEvent(
            type="usage",
            prompt_tokens=24,
            completion_tokens=1,
            total_tokens=25,
        )
        yield StreamEvent(type="done", content_index=0)


def test_core_harness_forwards_reasoning_effort() -> None:
    class EffortRegistry:
        def __init__(self) -> None:
            self.efforts: list[Optional[str]] = []

        async def stream(
            self,
            model_id: str,
            messages: list[Message],
            tools: list[dict[str, Any]],
            reasoning_effort: Optional[str] = None,
        ):
            del model_id, messages, tools
            self.efforts.append(reasoning_effort)
            yield StreamEvent(type="text_delta", content_index=0, delta="done")
            yield StreamEvent(type="done", content_index=0)

    registry = EffortRegistry()
    harness = CoreHarness(
        registry=registry,  # type: ignore[arg-type]
        model_id="openai:gpt-5.6-luna",
        system_prompt="Be useful.",
        config=HarnessConfig(max_turns=1),
        reasoning_effort="high",
    )

    result = asyncio.run(harness.run("Do it"))

    assert result.output_text == "done"
    assert registry.efforts == ["high"]


def call_fake_harness(
    *,
    emit_usage: bool = True,
    prompt_tokens: int = 10,
    context_limit: int = 100,
    context_warn_threshold: Optional[int] = None,
) -> tuple[FakeRegistry, EventSink, Any]:
    registry = FakeRegistry(emit_usage=emit_usage, prompt_tokens=prompt_tokens)
    sink = EventSink()
    harness = CoreHarness(
        registry=registry,  # type: ignore[arg-type]
        model_id="fake:test-model",
        system_prompt="You are a concise assistant.",
        config=HarnessConfig(
            context_limits={"fake:test-model": context_limit},
            context_warn_threshold=context_warn_threshold,
        ),
        tools=[Tool(get_weather)],
        sink=sink,
    )
    result = asyncio.run(harness.run("What is the weather in San Francisco?"))
    return registry, sink, result


def bulky_result() -> str:
    return "PAYLOAD-" + ("x" * 4000)


class RepeatToolRegistry:

    def __init__(self, n_calls: int = 8) -> None:
        self.n_calls = n_calls
        self.calls: list[list[Message]] = []

    async def stream(self, model_id: str, messages: list[Message], tools: list[dict[str, Any]]):
        del model_id, tools
        self.calls.append(list(messages))
        n_tools = sum(1 for message in messages if message.role == "tool")
        if n_tools < self.n_calls:
            idx = n_tools
            yield StreamEvent(
                type="toolcall_start",
                content_index=0,
                tool_call_id=f"call-{idx}",
                tool_name="bulky_result",
            )
            yield StreamEvent(type="toolcall_delta", content_index=0, delta="{}")
            yield StreamEvent(type="usage", prompt_tokens=8, completion_tokens=2, total_tokens=10)
            yield StreamEvent(type="done", content_index=0)
            return
        yield StreamEvent(type="text_delta", content_index=0, delta="done")
        yield StreamEvent(type="usage", prompt_tokens=8, completion_tokens=2, total_tokens=10)
        yield StreamEvent(type="done", content_index=0)


def _tool_group(
    call_id: str,
    name: str,
    result: str,
    *,
    arguments: Optional[dict[str, Any]] = None,
) -> list[Message]:
    payload = arguments if arguments is not None else {}
    return [
        Message(
            role="assistant",
            content="",
            tool_calls=[
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(payload)},
                }
            ],
        ),
        Message(role="tool", content=result, tool_call_id=call_id),
    ]


def test_bound_tool_result_keeps_40_60_head_tail() -> None:
    text = "START-" + ("x" * 200) + "-END"
    bounded = bound_tool_result(text, max_chars=80)
    assert len(bounded) == 80
    assert bounded.startswith("START-")
    assert bounded.endswith("-END")
    assert "tool result truncated" in bounded
    assert "full output" not in bounded
    assert "tool_outputs" not in bounded


def test_all_tool_results_are_sent_during_a_run() -> None:
    registry = RepeatToolRegistry(n_calls=8)
    harness = CoreHarness(
        registry=registry,  # type: ignore[arg-type]
        model_id="fake:test-model",
        system_prompt="system",
        config=HarnessConfig(
            max_turns=16,
            tool_result_max_chars=4_000,
        ),
        tools=[Tool(bulky_result)],
    )

    result = asyncio.run(harness.run("inspect files"))

    persisted = [message for message in result.messages if message.role == "tool"]
    assert len(persisted) == 8
    assert all("PAYLOAD-" in str(message.content) for message in persisted)
    last_sent = [message for message in registry.calls[-1] if message.role == "tool"]
    assert len(last_sent) == 8
    assert not any(
        str(message.content).startswith(CLEARED_TOOL_RESULT_MARK)
        for message in last_sent
    )


def test_build_context_report_matches_model_payload() -> None:
    messages = [
        Message(role="system", content="sys"),
        Message(role="user", content="fix the tpm limit"),
    ]
    for index in range(3):
        messages.extend(_tool_group(f"c{index}", "bash", "B" * 800))

    report = build_context_report(messages, context_limit=100_000)
    assert report.message_count == 8
    assert report.tool_result_count == 3
    assert report.stubbed_result_count == 0
    assert report.sent_tokens == report.stored_tokens
    assert report.utilization is not None
    tool_bucket = next(bucket for bucket in report.buckets if bucket.role == "tool")
    sent_tool = next(bucket for bucket in report.sent_buckets if bucket.role == "tool")
    assert tool_bucket.count == 3
    assert sent_tool.tokens == tool_bucket.tokens
    assert report.messages[-1].stubbed is False


def test_build_context_report_matches_stored_when_under_budget() -> None:
    messages = [
        Message(role="system", content="sys"),
        Message(role="user", content="go"),
    ]
    messages.extend(_tool_group("c0", "bash", "B" * 800))
    report = build_context_report(messages, context_limit=100_000)
    assert report.sent_tokens == report.stored_tokens
    assert report.stubbed_result_count == 0


def test_large_tool_results_are_bounded_before_reentering_context() -> None:
    registry = LargeToolRegistry()
    sink = EventSink()
    harness = CoreHarness(
        registry=registry,  # type: ignore[arg-type]
        model_id="fake:test-model",
        system_prompt="system",
        config=HarnessConfig(tool_result_max_chars=80),
        tools=[Tool(large_tool_result)],
        sink=sink,
    )

    result = asyncio.run(harness.run("run the tool"))

    tool_messages = [message for message in result.messages if message.role == "tool"]
    assert len(tool_messages) == 1
    bounded = str(tool_messages[0].content)
    assert len(bounded) == 80
    assert bounded.startswith("START-")
    assert bounded.endswith("-END")
    assert "tool result truncated" in bounded
    completed = [
        event for event in sink.events
        if event.event_type == "tool_execution_completed"
    ]
    assert completed[0].payload["result"] == bounded
    assert completed[0].payload["truncated"] is True
    assert completed[0].payload["original_chars"] == 210
    assert "tool result truncated" in str(registry.calls[1][-1].content)


def test_truncated_tool_results_are_not_spilled_to_disk(tmp_path: Path) -> None:
    registry = LargeToolRegistry()
    output_dir = tmp_path / ".symphony" / "tool_outputs"
    harness = CoreHarness(
        registry=registry,  # type: ignore[arg-type]
        model_id="fake:test-model",
        system_prompt="system",
        config=HarnessConfig(tool_result_max_chars=120),
        tools=[Tool(large_tool_result)],
    )

    result = asyncio.run(harness.run("run the tool"))
    tool_messages = [message for message in result.messages if message.role == "tool"]
    assert len(tool_messages) == 1
    bounded = str(tool_messages[0].content)
    original = "START-" + ("x" * 200) + "-END"
    assert bounded == str(registry.calls[1][-1].content)
    assert len(bounded) == 120
    assert bounded.startswith("START-")
    assert bounded.endswith("-END")
    assert "tool result truncated" in bounded
    assert original not in bounded
    assert "full output" not in bounded
    assert "tool_outputs" not in bounded
    assert ".symphony" not in bounded
    assert not output_dir.exists()
    assert not list(tmp_path.rglob("*.txt"))


def test_core_harness_runs_tool_loop_with_usage_and_context() -> None:
    registry, sink, result = call_fake_harness(prompt_tokens=10, context_limit=100)

    assert result.output_text == "It is sunny in San Francisco."
    assert len(registry.calls) == 2
    assert registry.calls[0]["messages"][0].role == "system"
    assert registry.calls[0]["tools"][0]["name"] == "get_weather"
    assert result.tool_calls[0].name == "get_weather"
    assert result.tool_calls[0].arguments == {"city": "San Francisco"}
    assert result.tool_calls[0].metadata == {"thought_signature": "signed-thought"}
    assistant = next(
        message
        for message in registry.calls[1]["messages"]
        if message.role == "assistant" and message.tool_calls
    )
    assert assistant.tool_call_metadata == {
        "call-weather": {"thought_signature": "signed-thought"}
    }
    assert result.usage.total_tokens == 38
    assert result.context_limit == 100
    assert result.context_left == 80

    event_types = [event.event_type for event in sink.events]
    assert event_types == [
        "run_started",
        "turn_started",
        "tool_call_started",
        "tool_call_delta",
        "usage",
        "turn_completed",
        "context",
        "tool_execution_started",
        "tool_execution_completed",
        "turn_started",
        "text_delta",
        "usage",
        "turn_completed",
        "context",
        "run_completed",
        "run_summary",
    ]
    usage_events = [event for event in sink.events if event.event_type == "usage"]
    assert usage_events[0].payload["cumulative_tokens"] == 12
    assert usage_events[0].payload["estimated"] is False
    context_events = [event for event in sink.events if event.event_type == "context"]
    assert context_events[0].payload["context_left"] == 90
    assert context_events[1].payload["context_left"] == 80
    assert "message_sizes" in context_events[0].payload
    assert context_events[0].payload["message_sizes"][0]["role"] == "system"
    assert _last_terminal(sink.events).payload["usage"]["total_tokens"] == 38


def test_context_limit_uses_gemini_family_fallback() -> None:
    state = HarnessState()

    assert state.context_limit("gemini:gemini-3.8-flash") == 1_048_576
    assert state.context_limit("gemini:gemini-flash-latest") == 1_048_576


def test_compaction_ratio_uses_current_model_context_limit() -> None:
    state = HarnessState(
        compactor=KeepSystemRecentCompactor(),
        context_compact_ratio=0.8,
    )

    assert not state.should_compact(
        estimated_tokens=79_999,
        context_limit=100_000,
    )
    assert state.should_compact(
        estimated_tokens=80_000,
        context_limit=100_000,
    )
    assert not state.should_compact(
        estimated_tokens=80_000,
        context_limit=200_000,
    )


def test_should_compact_takes_estimate_then_limit_positionally() -> None:
    state = HarnessState(
        compactor=KeepSystemRecentCompactor(),
        context_compact_ratio=0.8,
    )

    assert state.should_compact(80_000, 100_000)
    assert not state.should_compact(79_999, 100_000)
    assert not state.should_compact(80_000, None)


def test_core_harness_estimates_usage_when_provider_omits_it() -> None:
    _, sink, result = call_fake_harness(emit_usage=False, context_limit=10_000)

    usage_events = [event for event in sink.events if event.event_type == "usage"]
    assert len(usage_events) == 2
    assert all(event.payload["estimated"] is True for event in usage_events)
    assert usage_events[0].payload["prompt_tokens"] > 0
    assert usage_events[0].payload["completion_tokens"] > 0
    assert result.usage.total_tokens == sum(
        event.payload["total_tokens"] for event in usage_events
    )
    assert result.context_left is not None


def test_core_harness_emits_context_warning_below_threshold() -> None:
    _, sink, result = call_fake_harness(
        prompt_tokens=90,
        context_limit=100,
        context_warn_threshold=15,
    )

    event_types = [event.event_type for event in sink.events]
    assert "context_warning" in event_types
    warning = next(
        event for event in sink.events if event.event_type == "context_warning"
    )
    assert warning.payload["threshold"] == 15
    assert warning.payload["context_left"] == 10
    assert result.context_left == 0


def test_core_harness_compacts_when_context_left_is_low() -> None:
    registry = FakeRegistry(prompt_tokens=90)
    sink = EventSink()
    harness = CoreHarness(
        registry=registry,  # type: ignore[arg-type]
        model_id="fake:test-model",
        system_prompt="You are a concise assistant.",
        config=HarnessConfig(
            max_turns=8,
            context_limits={"fake:test-model": 100},
            context_compact_ratio=0.8,
            compaction_keep_recent_tools=2,
        ),
        tools=[Tool(get_weather)],
        sink=sink,
        addons=[CompactionAddon(KeepSystemRecentCompactor(keep_recent_tools=2))],
    )
    prior = [Message(role="user", content=f"earlier task {index}") for index in range(6)]
    result = asyncio.run(
        harness.run("What is the weather in San Francisco?", conversation=prior)
    )

    event_types = [event.event_type for event in sink.events]
    assert "compaction_started" in event_types
    assert "compaction_completed" in event_types
    compact_index = event_types.index("compaction_started")
    assert event_types[compact_index : compact_index + 2] == [
        "compaction_started",
        "compaction_completed",
    ]
    first_turn = event_types.index("turn_started")
    second_turn = event_types.index("turn_started", first_turn + 1)
    assert first_turn < compact_index < second_turn

    completed = next(
        event for event in sink.events if event.event_type == "compaction_completed"
    )
    assert completed.payload["message_count_after"] < completed.payload["message_count_before"]
    assert len(registry.calls[1]["messages"]) < len(registry.calls[0]["messages"]) + 2
    assert registry.calls[1]["messages"][0].role == "system"
    assert any(
        message.role == "user" and message.content == "earlier task 0"
        for message in registry.calls[1]["messages"]
    )
    assert result.output_text == "It is sunny in San Francisco."


def test_message_size_breakdown_accounts_per_message() -> None:
    messages = [
        Message(role="system", content="You are helpful."),
        Message(role="user", content="Hello there"),
    ]
    sizes = message_size_breakdown(messages)
    assert [entry["role"] for entry in sizes] == ["system", "user"]
    assert all(entry["tokens"] >= 1 for entry in sizes)
    assert estimate_prompt_tokens(messages) == sum(entry["tokens"] for entry in sizes)


def test_tool_protocol_normalization_drops_orphans_and_incomplete_groups() -> None:
    messages = [
        Message(role="system", content="system"),
        Message(role="tool", content="orphan", tool_call_id="missing"),
        Message(
            role="assistant",
            content="",
            tool_calls=[
                {
                    "id": "call-a",
                    "type": "function",
                    "function": {"name": "a", "arguments": "{}"},
                },
                {
                    "id": "call-b",
                    "type": "function",
                    "function": {"name": "b", "arguments": "{}"},
                },
            ],
        ),
        Message(role="tool", content="a", tool_call_id="call-a"),
        Message(role="user", content="latest"),
    ]

    normalized = normalize_tool_protocol(messages)
    assert [(message.role, message.content) for message in normalized] == [
        ("system", "system"),
        ("user", "latest"),
    ]


def test_compactor_keeps_complete_tool_group_even_above_message_budget() -> None:
    messages = [
        Message(role="system", content="system"),
        Message(role="user", content="old"),
        Message(
            role="assistant",
            content="",
            tool_calls=[
                {
                    "id": "call-a",
                    "type": "function",
                    "function": {"name": "a", "arguments": "{}"},
                },
                {
                    "id": "call-b",
                    "type": "function",
                    "function": {"name": "b", "arguments": "{}"},
                },
            ],
        ),
        Message(role="tool", content="a", tool_call_id="call-a"),
        Message(role="tool", content="b", tool_call_id="call-b"),
    ]

    compacted = asyncio.run(
        KeepSystemRecentCompactor(keep_recent_tools=2).compact(
            messages,
            turn=0,
            context_limit=100,
            tokens_used=50,
            context_left=50,
        )
    )
    assert [message.role for message in compacted] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
    ]
    assert compacted[1].content == "old"


def test_tool_protocol_normalization_matches_stringified_tool_ids() -> None:
    messages = [
        Message(
            role="assistant",
            content="",
            tool_calls=[
                {
                    "id": "1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        ),
        Message.model_construct(role="tool", content="contents", tool_call_id=1),
        Message(role="tool", content="contents", tool_call_id="1"),
    ]

    normalized = normalize_tool_protocol(messages)

    assert normalized == messages[:2]


def test_compactor_keeps_the_task_and_user_messages_and_summarizes_the_rest() -> None:
    messages = [Message(role="system", content="system"), Message(role="user", content="original task")]
    for index in range(5):
        messages.append(Message(role="assistant", content=f"ack {index}"))
        messages.append(Message(role="user", content=f"follow-up {index}"))

    compacted = asyncio.run(
        KeepSystemRecentCompactor(keep_recent_tools=3).compact(
            messages, turn=0, context_limit=8_000, tokens_used=400, context_left=7_600)
    )

    assert [m.content for m in compacted[:5]] == ["system", "original task", "follow-up 0", "follow-up 1",
                                                  "follow-up 2"]
    assert str(compacted[5].content).startswith(COMPACTED_CONTEXT_MARK)
    assert [m.content for m in compacted[6:]] == ["follow-up 3", "ack 4", "follow-up 4"]


def test_compactor_summarizes_dropped_tool_paths() -> None:
    messages = [
        Message(role="system", content="system"),
        Message(role="user", content="original task"),
        Message(role="assistant", content="ok"),
    ]
    for index, path in enumerate(("src/a.py", "src/b.py", "src/c.py")):
        messages.append(Message(role="user", content=f"follow-up {index}"))
        messages.extend(
            _tool_group(
                f"old-{index}",
                "read_file",
                "Z" * 200,
                arguments={"path": path},
            )
        )

    compacted = asyncio.run(
        KeepSystemRecentCompactor(keep_recent_tools=1).compact(
            messages,
            turn=0,
            context_limit=50_000,
            tokens_used=400,
            context_left=40_000,
        )
    )
    assert compacted[1].content == "original task"
    summary = str(compacted[4].content)
    assert summary.startswith(COMPACTED_CONTEXT_MARK)
    assert "src/a.py" in summary
    assert "src/b.py" in summary
    assert "read_file" in summary
    assert [m.content for m in compacted[2:4]] == ["follow-up 0", "follow-up 1"]
    tools = [message for message in compacted if message.role == "tool"]
    assert len(tools) == 1
    assert tools[0].content == "Z" * 200


def test_compactor_never_stubs_protected_tool_results() -> None:
    messages = [
        Message(role="system", content="system"),
        Message(role="user", content="original task"),
        Message(role="assistant", content="ok"),
        Message(role="user", content="inspect"),
    ]
    messages.extend(
        _tool_group(
            "huge",
            "read_file",
            "Z" * 8000,
            arguments={"path": "src/huge.py"},
        )
    )

    before = estimate_prompt_tokens(messages)
    compacted = asyncio.run(
        KeepSystemRecentCompactor(
            keep_recent_tools=3,
            target_tokens=200,
        ).compact(
            messages,
            turn=0,
            context_limit=50_000,
            tokens_used=before,
            context_left=40_000,
        )
    )
    tools = [message for message in compacted if message.role == "tool"]
    assert len(tools) == 1
    assert tools[0].content == "Z" * 8000


def test_compactor_keeps_last_tool_results_in_one_user_tool_loop() -> None:
    messages = [
        Message(role="system", content="system"),
        Message(role="user", content="original task"),
    ]
    for index in range(20):
        messages.extend(
            _tool_group(
                f"loop-{index}",
                "read_file",
                f"BODY-{index}-" + ("Z" * 40),
                arguments={"path": f"src/file{index}.py"},
            )
        )

    compacted = asyncio.run(
        KeepSystemRecentCompactor(keep_recent_tools=10).compact(
            messages,
            turn=0,
            context_limit=50_000,
            tokens_used=10_000,
            context_left=40_000,
        )
    )

    assert compacted[0].role == "system"
    assert compacted[1].content == "original task"
    assert str(compacted[2].content).startswith(COMPACTED_CONTEXT_MARK)
    assert "src/file0.py" in str(compacted[2].content)
    assert "read_file" in str(compacted[2].content)
    assert all(message.content != "BODY-0-" + ("Z" * 40) for message in compacted)

    recent = compacted[3:]
    assert len(recent) == 20
    tools = [message for message in recent if message.role == "tool"]
    assert len(tools) == 10
    assert tools[-1].content == "BODY-19-" + ("Z" * 40)
    assert tools[0].content == "BODY-10-" + ("Z" * 40)
    assert all(
        f"BODY-{index}-" + ("Z" * 40) not in [message.content for message in compacted]
        for index in range(10)
    )


def test_plan_keep_drop_stops_at_the_token_cap_before_the_result_count() -> None:
    messages = [Message(role="system", content="system"), Message(role="user", content="task")]
    for index in range(40):
        messages.extend(_tool_group(f"c{index}", "read_file", "Z" * 4_000, arguments={"path": f"{index}.py"}))

    def kept(**options: Any) -> int:
        plan = plan_keep_drop(messages, keep_recent_tools=32, tokens_used=160_000, **options)
        return sum(message.role == "tool" for block in plan.kept for message in block)

    assert kept() == 32
    assert kept(target_tokens=10_300) == 10
    assert kept(target_tokens=1) == 1


def test_plan_keep_drop_caps_what_stays_by_how_much_is_in_use() -> None:
    messages = [Message(role="system", content="system"), Message(role="user", content="task")]
    for index in range(20):
        messages.append(Message(role="assistant", content="a" * 400))
        messages.append(Message(role="user", content=f"{index:02}" + "u" * 398))

    plan = plan_keep_drop(messages, keep_recent_tools=32)

    total = estimate_prompt_tokens(messages)
    assert 0 < estimate_prompt_tokens([m for block in plan.kept for m in block]) <= total / 4
    assert 0 < estimate_prompt_tokens(plan.pinned) <= total / 8
    older = messages[2 : len(messages) - sum(map(len, plan.kept))]
    assert plan.pinned == [m for m in older if m.role == "user"][-len(plan.pinned):]
    assert all(message.role in {"assistant", "user"} for message in plan.dropped_messages)


def test_plan_keep_drop_keeps_tool_groups_whole_and_drops_nothing_when_all_fits() -> None:
    messages = [
        Message(role="system", content="system"),
        Message(role="user", content="task"),
        Message(role="assistant", content="old"),
        *_tool_group("call-1", "read_file", "body", arguments={"path": "x.py"}),
        *_tool_group("call-2", "read_file", "body", arguments={"path": "y.py"}),
        Message(role="assistant", content="done"),
    ]

    tight = plan_keep_drop(messages, keep_recent_tools=1, tokens_used=10_000)
    assert [m.role for block in tight.dropped for m in block] == ["assistant", "assistant", "tool"]
    assert [m.role for block in tight.kept for m in block] == ["assistant", "tool", "assistant"]

    roomy = plan_keep_drop(messages, keep_recent_tools=2, tokens_used=10_000)
    assert roomy.dropped == []


def test_plan_keep_drop_does_not_mistake_reports_or_summaries_for_the_user() -> None:
    report = Message(role="user", content='<inbox-item id="1" kind="job">\nexit 0\n</inbox-item>')
    summary = Message(role="user", content=f"{COMPACTED_CONTEXT_MARK}\n<summary>\nold notes\n</summary>")
    messages = [Message(role="system", content="s"), Message(role="user", content="task"), summary, report,
                Message(role="user", content="never touch billing"), Message(role="assistant", content="ok " * 50)]

    plan = plan_keep_drop(messages, keep_recent_tools=1, tokens_used=10_000)

    assert [m.content for m in plan.pinned] == ["never touch billing"]
    assert plan.previous is summary
    assert plan.dropped_messages == [summary, report]


def test_compaction_addon_fork_uses_fresh_compactor_with_same_settings() -> None:
    parent = CompactionAddon(
        KeepSystemRecentCompactor(keep_recent_tools=4, target_tokens=900)
    )
    child = parent.fork_for_child(None)
    assert isinstance(child.compactor, KeepSystemRecentCompactor)
    assert child.compactor is not parent.compactor
    assert child.compactor.keep_recent_tools == 4
    assert child.compactor.target_tokens == 900
    assert child.keep_recent_tools == 4


def test_state_compact_marks_manual_and_reports_context_limit() -> None:
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        events.append((event_type, payload))

    messages = [Message(role="system", content="system")]
    messages.extend(Message(role="assistant", content=f"m{index}") for index in range(6))
    state = HarnessState(compactor=KeepSystemRecentCompactor(keep_recent_tools=2))

    compacted = asyncio.run(
        state.compact(
            messages,
            turn=0,
            context_limit=5_000,
            tokens_used=40,
            context_left=4_960,
            emit=emit,
            manual=True,
        )
    )

    assert len(compacted) < len(messages)
    assert [name for name, _ in events] == ["compaction_started", "compaction_completed"]
    started, completed = events[0][1], events[1][1]
    assert started["manual"] is True
    assert completed["manual"] is True
    assert completed["context_limit"] == 5_000
    assert completed["message_count_before"] == len(messages)
    assert completed["message_count_after"] == len(compacted)
    assert completed["estimated_tokens_before"] == estimate_prompt_tokens(messages)
    assert completed["estimated_tokens_after"] == estimate_prompt_tokens(compacted)

    with pytest.raises(RuntimeError, match="no compactor is mounted"):
        asyncio.run(
            HarnessState().compact(
                messages, turn=0, context_limit=None, tokens_used=0, context_left=None, emit=emit
            )
        )


def test_harness_turn_path_summarises_one_user_tool_loop() -> None:
    class CountingLoopRegistry:

        def __init__(self, n_calls: int = 16) -> None:
            self.n_calls = n_calls
            self.calls: list[list[Message]] = []

        async def stream(
            self,
            model_id: str,
            messages: list[Message],
            tools: list[dict[str, Any]],
        ):
            del model_id, tools
            self.calls.append(list(messages))
            if len(self.calls) <= self.n_calls:
                idx = len(self.calls) - 1
                yield StreamEvent(
                    type="toolcall_start",
                    content_index=0,
                    tool_call_id=f"call-{idx}",
                    tool_name="bulky_result",
                )
                yield StreamEvent(type="toolcall_delta", content_index=0, delta="{}")
                yield StreamEvent(
                    type="usage", prompt_tokens=8, completion_tokens=2, total_tokens=10
                )
                yield StreamEvent(type="done", content_index=0)
                return
            yield StreamEvent(type="text_delta", content_index=0, delta="done")
            yield StreamEvent(
                type="usage", prompt_tokens=8, completion_tokens=2, total_tokens=10
            )
            yield StreamEvent(type="done", content_index=0)

    registry = CountingLoopRegistry(n_calls=16)
    sink = EventSink()
    harness = CoreHarness(
        registry=registry,  # type: ignore[arg-type]
        model_id="fake:test-model",
        system_prompt="system",
        config=HarnessConfig(
            max_turns=32,
            tool_result_max_chars=80,
            context_limits={"fake:test-model": 200},
            context_compact_ratio=0.8,
            context_target_tokens=50,
        ),
        tools=[Tool(bulky_result)],
        sink=sink,
        addons=[CompactionAddon(KeepSystemRecentCompactor(keep_recent_tools=10))],
    )

    result = asyncio.run(harness.run("inspect files"))

    event_types = [event.event_type for event in sink.events]
    assert "compaction_started" in event_types
    assert "compaction_completed" in event_types
    assert any(
        str(message.content).startswith(COMPACTED_CONTEXT_MARK)
        for message in result.messages
    )
    tools = [message for message in result.messages if message.role == "tool"]
    assert 0 < len(tools) <= 10
    assert "PAYLOAD-" in str(tools[-1].content)
    assert not any(
        message.role == "tool" and "call-0" == message.tool_call_id
        for message in result.messages
    )
    last_sent_tools = [message for message in registry.calls[-1] if message.role == "tool"]
    assert len(last_sent_tools) <= 10


class ImageEchoRegistry:
    def __init__(self) -> None:
        self.calls: list[list[Message]] = []

    async def stream(self, model_id: str, messages: list[Message], tools: list[dict[str, Any]]):
        del model_id, tools
        self.calls.append(list(messages))
        yield StreamEvent(type="text_delta", content_index=0, delta="seen")
        yield StreamEvent(type="usage", prompt_tokens=12, completion_tokens=1, total_tokens=13)
        yield StreamEvent(type="done", content_index=0)


def test_harness_forwards_multimodal_user_content() -> None:
    registry = ImageEchoRegistry()
    harness = CoreHarness(
        registry=registry,  # type: ignore[arg-type]
        model_id="fake:test-model",
        system_prompt="system",
        config=HarnessConfig(context_limits={"fake:test-model": 1000}),
        tools=[],
    )
    payload = "a" * 20_000
    user_input = [
        {"type": "text", "text": "what is this?"},
        {"type": "image", "media_type": "image/png", "data": payload, "filename": "shot.png"},
    ]

    result = asyncio.run(harness.run(user_input))

    user = [message for message in registry.calls[0] if message.role == "user"][0]
    assert user.content == user_input
    assert result.output_text == "seen"
    sizes = [
        event.payload["context"]["message_sizes"]
        for event in harness.sink.events
        if event.event_type == "run_completed"
    ]
    user_tokens = next(item["tokens"] for item in sizes[0] if item["role"] == "user")
    assert user_tokens < 2_000


class ImageToolRegistry:
    def __init__(self) -> None:
        self.calls: list[list[Message]] = []

    async def stream(self, model_id: str, messages: list[Message], tools: list[dict[str, Any]]):
        del model_id, tools
        self.calls.append(list(messages))
        if len(self.calls) == 1:
            yield StreamEvent(
                type="toolcall_start",
                content_index=0,
                tool_call_id="call-image",
                tool_name="look_at_shot",
            )
            yield StreamEvent(type="toolcall_delta", content_index=0, delta="{}")
            yield StreamEvent(type="usage", prompt_tokens=1, completion_tokens=1, total_tokens=2)
            yield StreamEvent(type="done", content_index=0)
            return
        yield StreamEvent(type="text_delta", content_index=0, delta="a cat")
        yield StreamEvent(type="usage", prompt_tokens=1, completion_tokens=1, total_tokens=2)
        yield StreamEvent(type="done", content_index=0)


def look_at_shot() -> list[dict[str, str]]:
    return [
        {"type": "text", "text": "Read image shot.png (image/png, 300 bytes)"},
        {
            "type": "image",
            "media_type": "image/png",
            "data": "a" * 300,
            "filename": "shot.png",
        },
    ]


def test_harness_forwards_image_tool_results_without_dumping_bytes() -> None:
    registry = ImageToolRegistry()
    sink = EventSink()
    harness = CoreHarness(
        registry=registry,  # type: ignore[arg-type]
        model_id="fake:test-model",
        system_prompt="system",
        config=HarnessConfig(tool_result_max_chars=80),
        tools=[Tool(look_at_shot)],
        sink=sink,
    )

    result = asyncio.run(harness.run("look"))

    tool_message = next(message for message in result.messages if message.role == "tool")
    assert isinstance(tool_message.content, list)
    assert tool_message.content[1]["data"] == "a" * 300
    followup = registry.calls[1][-1]
    assert followup.role == "tool"
    assert followup.content[1]["data"] == "a" * 300
    completed = [
        event
        for event in sink.events
        if event.event_type == "tool_execution_completed"
    ]
    preview = completed[0].payload["result"]
    assert "Read image shot.png" in preview
    assert "a" * 50 not in preview
    assert result.output_text == "a cat"


def test_cancelling_the_run_task_stops_harness() -> None:
    class SlowRegistry:
        async def stream(self, model_id, messages, tools):
            del model_id, messages, tools
            yield StreamEvent(type="text_delta", delta="hello")
            await asyncio.sleep(30)
            yield StreamEvent(type="done")

    sink = EventSink()
    harness = CoreHarness(
        registry=SlowRegistry(),  # type: ignore[arg-type]
        model_id="fake:test-model",
        system_prompt="You are a concise assistant.",
        config=HarnessConfig(context_limits={"fake:test-model": 100}),
        tools=[Tool(get_weather)],
        sink=sink,
    )

    async def _run() -> None:
        task = asyncio.create_task(harness.run("What is the weather in San Francisco?"))
        await asyncio.sleep(0.05)
        task.cancel()
        await task

    with pytest.raises(HarnessCancelled, match="cancelled"):
        asyncio.run(_run())
    assert sink.events[0].event_type == "run_started"
    assert _last_terminal(sink.events).event_type == "run_cancelled"
    assert _last_terminal(sink.events).payload["reason"] == "cancelled"
    assert sink.events[-1].event_type == "run_summary"


def test_cut_off_stream_keeps_partial_text_and_reports_interruption() -> None:
    class CutOffRegistry:
        async def stream(self, model_id, messages, tools):
            del model_id, messages, tools
            yield StreamEvent(type="text_delta", delta="partial reply")

    sink = EventSink()
    harness = CoreHarness(
        registry=CutOffRegistry(),  # type: ignore[arg-type]
        model_id="fake:test-model",
        system_prompt="system",
        config=HarnessConfig(context_limits={"fake:test-model": 100}),
        sink=sink,
    )

    result = asyncio.run(harness.run("continue the thought"))

    interrupted = next(event for event in sink.events if event.event_type == "response_interrupted")
    assert interrupted.payload["reason"] == "stream_ended"
    assert interrupted.payload["message"] == (
        "The response stream ended early. The response above may be incomplete."
    )
    assert "outage" not in interrupted.payload["message"].lower()
    assert result.output_text == "partial reply"
    assert _last_terminal(sink.events).event_type == "run_completed"


def test_sleep_during_response_names_sleep_not_a_provider() -> None:
    class SleepRegistry:
        async def stream(self, model_id, messages, tools):
            del model_id, messages, tools
            yield StreamEvent(type="text_delta", delta="before sleep")
            raise ConnectionError("computer went to sleep")

    sink = EventSink()
    harness = CoreHarness(
        registry=SleepRegistry(),  # type: ignore[arg-type]
        model_id="fake:test-model",
        system_prompt="system",
        config=HarnessConfig(context_limits={"fake:test-model": 100}),
        sink=sink,
    )

    result = asyncio.run(harness.run("go"))

    interrupted = next(event for event in sink.events if event.event_type == "response_interrupted")
    assert interrupted.payload["reason"] == "sleep"
    assert interrupted.payload["message"].startswith("Your computer went to sleep mid-response.")
    assert "may be incomplete" in interrupted.payload["message"]
    assert result.output_text == "before sleep"
    assert not any(event.event_type == "run_failed" for event in sink.events)


def test_provider_incomplete_event_reports_the_visible_response() -> None:
    class IncompleteRegistry:
        async def stream(self, model_id, messages, tools):
            del model_id, messages, tools
            yield StreamEvent(type="text_delta", delta="cut off")
            yield StreamEvent(type="incomplete", incomplete_reason="max_output_tokens")
            yield StreamEvent(type="done")

    sink = EventSink()
    harness = CoreHarness(
        registry=IncompleteRegistry(),  # type: ignore[arg-type]
        model_id="fake:test-model",
        system_prompt="system",
        config=HarnessConfig(context_limits={"fake:test-model": 100}),
        sink=sink,
    )

    result = asyncio.run(harness.run("go"))

    interrupted = next(event for event in sink.events if event.event_type == "response_interrupted")
    assert interrupted.payload["reason"] == "max_output_tokens"
    assert interrupted.payload["message"].startswith("The model reached its output token limit.")
    assert result.output_text == "cut off"
    assert result.stop_reason == "max_output_tokens"
    assert _last_terminal(sink.events).payload["stop_reason"] == "max_output_tokens"


def test_connection_drop_before_output_still_fails_the_run() -> None:
    class DropRegistry:
        async def stream(self, model_id, messages, tools):
            del model_id, messages, tools
            raise ConnectionError("connection reset")
            yield StreamEvent(type="done")

    sink = EventSink()
    harness = CoreHarness(
        registry=DropRegistry(),  # type: ignore[arg-type]
        model_id="fake:test-model",
        system_prompt="system",
        config=HarnessConfig(context_limits={"fake:test-model": 100}),
        sink=sink,
    )

    with pytest.raises(ConnectionError):
        asyncio.run(harness.run("go"))
    assert not any(event.event_type == "response_interrupted" for event in sink.events)
    assert _last_terminal(sink.events).event_type == "run_failed"


def test_e2e_two_tool_loop_answers_three_times_five() -> None:
    registry = TwoToolLoopRegistry()
    sink = EventSink()
    harness = CoreHarness(
        registry=registry,  # type: ignore[arg-type]
        model_id="fake:math-model",
        system_prompt=(
            "You must call call_tool_a, then call call_tool_b, then answer "
            "3 * 5 with only the number."
        ),
        config=HarnessConfig(
            max_turns=8,
            context_limits={"fake:math-model": 1000},
        ),
        tools=[Tool(call_tool_a), Tool(call_tool_b)],
        sink=sink,
    )

    result = asyncio.run(
        harness.run("Call both tools in order, then answer 3 * 5 only in number.")
    )

    assert result.output_text.strip() == "15"
    assert [tool_call.name for tool_call in result.tool_calls] == [
        "call_tool_a",
        "call_tool_b",
    ]
    assert result.tool_calls[0].arguments == {}
    assert result.tool_calls[1].arguments == {}
    assert len(registry.calls) == 3
    assert result.usage.total_tokens == 61

    event_types = [event.event_type for event in sink.events]
    assert event_types[0] == ControlPlaneEventType.RUN_STARTED.value
    assert event_types.count("tool_execution_completed") == 2
    assert ControlPlaneEventType.RUN_COMPLETED.value in event_types
    assert event_types[-1] == ControlPlaneEventType.RUN_SUMMARY.value

    completed_tools = [
        event.payload["tool_name"]
        for event in sink.events
        if event.event_type == "tool_execution_completed"
    ]
    assert completed_tools == ["call_tool_a", "call_tool_b"]
    assert _last_terminal(sink.events).payload["output_text"] == "15"


def call_live_core_harness() -> tuple[EventSink, object]:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        pytest.skip("Set OPENAI_API_KEY to run the core harness integration test.")
    if os.getenv("RUN_LIVE_OPENAI_TESTS") != "1":
        pytest.skip("Set RUN_LIVE_OPENAI_TESTS=1 to run the core harness integration test.")

    model_name = os.getenv("OPENAI_TEST_MODEL", "gpt-4o-mini")
    registry = ModelRegistry()
    registry.register(
        "openai",
        OpenAIProvider(
            api_key=api_key,
            base_url="https://api.openai.com/v1",
        ),
    )
    sink = EventSink()
    harness = CoreHarness(
        registry=registry,
        model_id=f"openai:{model_name}",
        system_prompt=(
            "You are a concise assistant. Always call get_weather for weather "
            "questions and then answer with the tool result verbatim."
        ),
        config=HarnessConfig(),
        tools=[Tool(get_weather)],
        sink=sink,
    )

    try:
        result = asyncio.run(harness.run("What is the weather in San Francisco?"))
    except httpx.RequestError as exc:
        pytest.skip(f"OpenAI endpoint unavailable in this environment: {exc}")
    return sink, result


def call_live_two_tool_math_harness() -> tuple[EventSink, object]:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        pytest.skip("Set OPENAI_API_KEY to run the core harness integration test.")
    if os.getenv("RUN_LIVE_OPENAI_TESTS") != "1":
        pytest.skip("Set RUN_LIVE_OPENAI_TESTS=1 to run the core harness integration test.")

    model_name = os.getenv("OPENAI_TEST_MODEL", "gpt-4o-mini")
    registry = ModelRegistry()
    registry.register(
        "openai",
        OpenAIProvider(
            api_key=api_key,
            base_url="https://api.openai.com/v1",
        ),
    )
    sink = EventSink()
    harness = CoreHarness(
        registry=registry,
        model_id=f"openai:{model_name}",
        system_prompt=(
            "You are a careful tool-using assistant. You MUST call call_tool_a first, "
            "then call call_tool_b, and only after both tools have returned should you "
            "answer the arithmetic. Final answer must be only the number for 3 * 5."
        ),
        config=HarnessConfig(max_turns=8),
        tools=[Tool(call_tool_a), Tool(call_tool_b)],
        sink=sink,
    )

    try:
        result = asyncio.run(
            harness.run(
                "Call call_tool_a, then call_tool_b, then answer 3 * 5 only in number."
            )
        )
    except httpx.RequestError as exc:
        pytest.skip(f"OpenAI endpoint unavailable in this environment: {exc}")
    return sink, result


def test_core_harness_runs_tool_loop() -> None:
    sink, result = call_live_core_harness()
    assert "San Francisco" in result.output_text
    assert "sunny" in result.output_text.lower()
    assert result.tool_calls[0].name == "get_weather"
    assert result.tool_calls[0].arguments == {"city": "San Francisco"}
    assert result.usage.total_tokens > 0
    event_types = [event.event_type for event in sink.events]
    assert event_types[0] == "run_started"
    assert "tool_call_delta" in event_types
    assert "tool_call_started" in event_types
    assert "tool_execution_completed" in event_types
    assert "context" in event_types
    assert "run_completed" in event_types
    assert event_types[-1] == "run_summary"
    completed = _last_terminal(sink.events)
    assert completed.payload["usage"]["total_tokens"] > 0
    assert "message_sizes" in completed.payload["context"]


def test_e2e_live_two_tool_loop_answers_three_times_five() -> None:
    sink, result = call_live_two_tool_math_harness()
    assert result.output_text.strip() == "15"
    tool_names = [tool_call.name for tool_call in result.tool_calls]
    assert tool_names == ["call_tool_a", "call_tool_b"]
    event_types = [event.event_type for event in sink.events]
    assert event_types[0] == "run_started"
    assert "run_completed" in event_types
    assert event_types[-1] == "run_summary"
    completed_tools = [
        event.payload["tool_name"]
        for event in sink.events
        if event.event_type == "tool_execution_completed"
    ]
    assert completed_tools == ["call_tool_a", "call_tool_b"]
