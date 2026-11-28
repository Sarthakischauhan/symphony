"""A run's status comes from its root agent's terminal event, not a subagent's."""

from __future__ import annotations

import asyncio
from typing import Any

from core_harness import EventSink

from core_server import RunContext, RunManager
from core_server.runs import ManagedEventSink, RunRecord


def _sink() -> ManagedEventSink:
    return ManagedEventSink(RunRecord(run_id="r", context=RunContext(session_id="s")))


def test_a_subagent_failure_after_the_root_finishes_keeps_the_run_completed() -> None:
    async def scenario() -> ManagedEventSink:
        sink = _sink()
        await sink.deliver("run_started", {"agent_id": "root", "parent_id": None})
        await sink.deliver("run_completed", {"agent_id": "root", "parent_id": None})
        # A background subagent shares the parent's sink and finishes later.
        await sink.deliver("run_failed", {"agent_id": "child", "parent_id": "root", "message": "child died"})
        return sink

    sink = asyncio.run(scenario())
    assert (sink.terminal_status, sink.terminal_error) == ("completed", None)
    assert [event.event_type for event in sink.record.events] == ["run_started", "run_completed", "run_failed"]


def test_a_subagent_completion_does_not_finish_a_failing_root() -> None:
    async def scenario() -> ManagedEventSink:
        sink = _sink()
        await sink.deliver("run_started", {"agent_id": "root", "parent_id": None})
        await sink.deliver("run_completed", {"agent_id": "child", "parent_id": "root"})
        await sink.deliver("run_failed", {"agent_id": "root", "parent_id": None, "message": "root died"})
        return sink

    sink = asyncio.run(scenario())
    assert (sink.terminal_status, sink.terminal_error) == ("failed", "root died")


def test_only_the_first_unparented_run_started_is_the_root() -> None:
    async def scenario() -> ManagedEventSink:
        sink = _sink()
        await sink.deliver("run_started", {"agent_id": "root", "parent_id": None})
        # An event with no parent_id from another agent is still not the root's.
        await sink.deliver("run_failed", {"agent_id": "other", "message": "not this run"})
        await sink.deliver("run_completed", {"agent_id": "root"})
        return sink

    sink = asyncio.run(scenario())
    assert sink.root_agent_id == "root"
    assert (sink.terminal_status, sink.terminal_error) == ("completed", None)


def test_an_unstamped_event_before_run_started_does_not_hide_the_root_failure() -> None:
    """An event with no sender (bash output, a slash command) must not become the root.

    Sanity's re-review case: tool_execution_output arriving first used to lock
    the root to None, so the real root's run_failed was ignored.
    """

    async def scenario() -> ManagedEventSink:
        sink = _sink()
        await sink.deliver("tool_execution_output", {"tool_call_id": "t", "delta": "x"})
        await sink.deliver("run_started", {"agent_id": "root", "parent_id": None})
        await sink.deliver("run_failed", {"agent_id": "root", "parent_id": None, "message": "boom"})
        return sink

    sink = asyncio.run(scenario())
    assert sink.root_agent_id == "root"
    assert (sink.terminal_status, sink.terminal_error) == ("failed", "boom")


def test_run_manager_takes_the_status_from_the_root_agent() -> None:
    async def scenario() -> tuple[str, str | None]:
        manager = RunManager()

        async def execute(_: str, sink: EventSink) -> None:
            await sink.emit("run_started", {"agent_id": "root", "parent_id": None})
            await sink.emit("run_failed", {"agent_id": "child", "parent_id": "root", "message": "child died"})
            await sink.emit("run_completed", {"agent_id": "root", "parent_id": None})
            await sink.emit("run_failed", {"agent_id": "late", "parent_id": "root", "message": "late child"})

        record = await manager.start(RunContext(session_id="s"), execute)
        assert record.task is not None
        await record.task
        return record.status, record.error

    assert asyncio.run(scenario()) == ("completed", None)


def test_unstamped_terminal_events_still_finish_the_run() -> None:
    async def scenario() -> Any:
        sink = _sink()
        await sink.deliver("run_failed", {"message": "boom"})
        return sink.terminal_status, sink.terminal_error

    assert asyncio.run(scenario()) == ("failed", "boom")
