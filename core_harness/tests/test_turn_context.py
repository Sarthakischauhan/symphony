"""Per-turn add-on context is appended to history, never written into earlier messages."""

from __future__ import annotations

import asyncio
from typing import Any

from core_ai.types import Message, StreamEvent
from core_harness.request_projection import reduce_request

from core_harness import (
    TURN_CONTEXT_MARK,
    Addon,
    CoreHarness,
    HarnessConfig,
    Tool,
    plan_keep_drop,
    with_turn_context,
)


class ScriptedRegistry:
    def __init__(self, turns: list[list[StreamEvent]]) -> None:
        self.turns = turns
        self.calls: list[list[Message]] = []

    async def stream(self, model_id: str, messages: list[Message], tools: list[dict[str, Any]]):
        del model_id, tools
        self.calls.append([message.model_copy(deep=True) for message in messages])
        for event in self.turns[min(len(self.calls) - 1, len(self.turns) - 1)]:
            yield event


def _usage() -> StreamEvent:
    return StreamEvent(type="usage", prompt_tokens=1, completion_tokens=1, total_tokens=2)


TOOL_TURN = [
    StreamEvent(type="toolcall_start", content_index=0, tool_call_id="call-1", tool_name="ping"),
    StreamEvent(type="toolcall_delta", content_index=0, delta="{}"),
    _usage(),
    StreamEvent(type="done"),
]
TEXT_TURN = [StreamEvent(type="text_delta", delta="done"), _usage(), StreamEvent(type="done")]


class ChangingMemory(Addon):

    name = "changing_memory"

    def __init__(self) -> None:
        self.turns = 0

    async def before_turn(self, **payload: Any) -> None:
        self.turns += 1
        payload["context"]["memory"] = f"memory block {self.turns}"


def _note(index: int) -> str:
    return f"{TURN_CONTEXT_MARK}\n\nmemory block {index}"


def _ping() -> str:
    return "pong"


def test_every_request_extends_the_previous_one() -> None:
    registry = ScriptedRegistry([TOOL_TURN, TEXT_TURN, TEXT_TURN])
    harness = CoreHarness(
        registry=registry,  # type: ignore[arg-type]
        model_id="fake:test",
        system_prompt="stable system",
        config=HarnessConfig(max_turns=4),
        tools=[Tool(_ping, name="ping")],
        addons=[ChangingMemory()],
    )
    first = asyncio.run(harness.run("task one"))
    asyncio.run(harness.run("task two", conversation=first.messages))

    assert len(registry.calls) == 3
    for earlier, later in zip(registry.calls, registry.calls[1:]):
        assert later[: len(earlier)] == earlier
    assert [m.content for m in registry.calls[0]] == ["stable system", "task one", _note(1)]
    assert registry.calls[1][-1].content == _note(2)
    assert [m.content for m in registry.calls[2][-2:]] == ["task two", _note(3)]
    assert _note(1) in [m.content for m in first.messages]


def test_with_turn_context_appends_only_what_changed() -> None:
    messages = [Message(role="system", content="s"), Message(role="user", content="task")]

    assert with_turn_context(messages, {}) is messages
    assert with_turn_context(messages, {"memory": ""}) is messages
    noted = with_turn_context(messages, {"a": "one", "b": "two"})
    assert noted[:2] == messages
    assert noted[-1].content == f"{TURN_CONTEXT_MARK}\n\none\n\ntwo"
    assert with_turn_context(noted, {"a": "one", "b": "two"}) is noted
    assert len(with_turn_context(noted, {"a": "three"})) == len(noted) + 1
    assert len(messages) == 2


def test_compaction_keeps_the_task_rather_than_a_context_note() -> None:
    note = Message(role="user", content=f"{TURN_CONTEXT_MARK}\n\nmemory")
    task = Message(role="user", content="task")
    replies = [Message(role="assistant", content=f"r{index}") for index in range(4)]

    plan = plan_keep_drop([note, task, *replies], keep_recent_tools=1)

    assert plan.leading == [task]


def test_the_request_too_large_fallback_keeps_the_task_not_the_note() -> None:
    def note(text: str) -> Message:
        return Message(role="user", content=f"{TURN_CONTEXT_MARK}\n\n{text}")

    messages = [Message(role="user", content="old task"), Message(role="assistant", content="old answer"),
                Message(role="user", content="current task"), note("one"), Message(role="assistant", content="a"),
                note("two"), Message(role="assistant", content="b")]

    reduced = reduce_request(messages)

    assert reduced is not None
    assert [message.content for message in reduced][1] == "current task"
