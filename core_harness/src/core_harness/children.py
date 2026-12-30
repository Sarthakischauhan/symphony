from __future__ import annotations

import asyncio
import functools
import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Callable, List, Optional, Sequence

from core_ai.types import Content, Message

from core_harness.addons import Addon
from core_harness.events import EventSink
from core_harness.inbox import InboxItem
from core_harness.types import HarnessCancelled, HarnessLimitExceeded, HarnessResult

if TYPE_CHECKING:
    from core_harness.loop import CoreHarness

STALL_SECONDS = 120.0
STALL_POLL_SECONDS = 5.0


@dataclass
class ChildConfig:
    model_id: Optional[str] = None
    max_turns: Optional[int] = None
    sink: Optional[EventSink] = None
    addons: Optional[Sequence[Addon]] = None
    addon_factory: Optional[Callable[["CoreHarness"], Sequence[Addon]]] = None
    system_prompt: Optional[str] = None
    tool_names: Optional[Sequence[str]] = None
    is_stallable_tool: Optional[Callable[[str], bool]] = None

    def merge(self, override: "ChildConfig") -> "ChildConfig":
        updates: dict[str, Any] = {}
        pairs = (
            ("model_id", override.model_id),
            ("max_turns", override.max_turns),
            ("sink", override.sink),
            ("addons", override.addons),
            ("addon_factory", override.addon_factory),
            ("system_prompt", override.system_prompt),
            ("tool_names", override.tool_names),
            ("is_stallable_tool", override.is_stallable_tool),
        )
        for name, value in pairs:
            if value not in (None, ""):
                updates[name] = value
        return replace(self, **updates)


@dataclass
class ChildIdentity:
    agent_id: str
    parent_id: Optional[str]
    spawn_depth: int
    label: str
    prompt_text: str
    sink: EventSink
    parent_session_id: str
    tool_call_id: str = ""


@dataclass
class ChildTask:
    child_id: str
    parent_id: str
    session_id: str
    label: str
    status: str = "running"
    output_text: str = ""
    task: asyncio.Task[None] | None = None
    child: Any = None
    identity: Any = None
    messages: list[Message] = field(default_factory=list)
    started_at: float = 0.0
    finished_at: float = 0.0
    current_tool: str = ""
    last_output_at: float = 0.0
    stalled: bool = False
    runs: int = 0
    wake: bool = True
    is_stallable_tool: Optional[Callable[[str], bool]] = None

    def snapshot(self) -> dict[str, Any]:
        elapsed = round((self.finished_at or time.monotonic()) - self.started_at, 1) if self.started_at else 0
        return {
            "child_id": self.child_id, "parent_id": self.parent_id, "session_id": self.session_id,
            "label": self.label, "status": self.status, "output_text": self.output_text,
            "model_id": self.child.model_id if self.child is not None else "", "elapsed_seconds": elapsed,
            "current_tool": self.current_tool, "stalled": self.stalled,
        }


async def announce_child(parent: "CoreHarness", child: "CoreHarness", identity: ChildIdentity) -> None:
    await parent.emit("agent_spawned", {
        "child_id": child.agent_id, "label": identity.label, "prompt": identity.prompt_text,
        "model_id": child.model_id, "depth": child.spawn_depth, "child_session_id": child.session_id,
        "parent_session_id": identity.parent_session_id, "tool_call_id": identity.tool_call_id,
        "max_turns": child.max_turns, "reasoning_effort": child.reasoning_effort,
    })


async def run_child(parent: "CoreHarness", child: "CoreHarness", prompt: Content, *, identity: ChildIdentity,
                    announce: bool = True, conversation: Optional[List[Message]] = None) -> HarnessResult:
    if announce:
        await announce_child(parent, child, identity)
    child._last_run_status = "running"
    try:
        result = await child.run(prompt, conversation=conversation)
        while await child.inbox.released():
            follow_up = await child.run(conversation=result.messages)
            follow_up.usage.add(result.usage)
            result = follow_up
    except asyncio.CancelledError:
        await _emit_child_failed(parent, child, identity, "cancelled", "Child cancelled", "HarnessCancelled")
        raise
    except (HarnessCancelled, HarnessLimitExceeded) as exc:
        kind = type(exc).__name__
        status = "cancelled" if isinstance(exc, HarnessCancelled) else "failed"
        await _emit_child_failed(parent, child, identity, status, str(exc), kind)
        return HarnessResult(output_text=f"error: subagent {kind}: {exc}", messages=[])
    except Exception as exc:
        await _emit_child_failed(parent, child, identity, "failed", str(exc), type(exc).__name__)
        return HarnessResult(output_text=f"error: subagent failed: {exc}", messages=[])
    child._last_run_status = "completed"
    await parent.emit("agent_completed", {"child_id": child.agent_id, "label": identity.label,
                                          "output_text": result.output_text, "usage": result.usage.model_dump()})
    return result


async def report_child(parent: "CoreHarness", record: ChildTask, text: str, *, event: str, wake: bool) -> None:
    await parent.inbox.post(InboxItem(
        session_id=record.identity.parent_session_id or parent.current_session_id, kind="subagent",
        source_id=record.child_id, content=text, wake=wake,
        key=f"subagent:{record.child_id}:{record.runs}:{event}",
        payload={"event": event, "status": record.status, "label": record.label, "run": record.runs}))


async def start_child(parent: "CoreHarness", child: "CoreHarness", prompt: Content,
                      identity: ChildIdentity, *,
                      is_stallable_tool: Optional[Callable[[str], bool]] = None) -> ChildTask:
    record = ChildTask(child.agent_id, parent.agent_id, child.session_id, identity.label,
                       child=child, identity=identity, is_stallable_tool=is_stallable_tool)
    parent.child_tasks[record.child_id] = record
    await announce_child(parent, child, identity)
    await continue_child(parent, record, prompt)
    return record


async def continue_child(parent: "CoreHarness", record: ChildTask, prompt: Content) -> None:
    if record.task is not None and not record.task.done():
        raise ValueError("child is still running")
    now = time.monotonic()
    record.status, record.output_text, record.current_tool, record.stalled = "running", "", "", False
    record.runs += 1
    record.started_at = record.last_output_at = now
    record.finished_at = 0.0
    record.task = asyncio.create_task(_run_background_child(parent, record, prompt), name=f"subagent:{record.child_id}")
    await asyncio.sleep(0)


async def _emit_child_failed(parent: "CoreHarness", child: "CoreHarness", identity: ChildIdentity,
                             status: str, message: str, error_type: str) -> None:
    child._last_run_status = status
    await parent.emit("agent_failed", {"child_id": child.agent_id, "label": identity.label,
                                       "message": message, "error_type": error_type})


def _observe_child_event(record: ChildTask, event_type: str, payload: dict[str, Any]) -> None:
    if payload.get("agent_id") != record.child_id:
        return
    if event_type in {"tool_execution_started", "tool_execution_output"}:
        record.last_output_at, record.stalled = time.monotonic(), False
        if event_type == "tool_execution_started":
            record.current_tool = str(payload.get("tool_name") or "")
    elif event_type in {"tool_execution_completed", "tool_execution_failed"}:
        record.current_tool, record.stalled = "", False


async def _watch_child_stalls(parent: "CoreHarness", record: ChildTask) -> None:
    stalls = 0
    while True:
        await asyncio.sleep(STALL_POLL_SECONDS)
        silent = time.monotonic() - record.last_output_at
        if _is_stallable(record) and not record.stalled and silent >= STALL_SECONDS:
            record.stalled = True
            stalls += 1
            notice = (f"Subagent {record.label} ({record.child_id}) tool {record.current_tool} has produced "
                      f"no output for {STALL_SECONDS:g} seconds.")
            await report_child(parent, record, notice, event=f"stalled:{stalls}", wake=False)
            await parent.emit("child_progress", {"child_id": record.child_id, "message": notice,
                                                 **record.snapshot()})


async def _run_background_child(parent: "CoreHarness", record: ChildTask, prompt: Content) -> None:
    unsubscribe = record.child.sink.subscribe(functools.partial(_observe_child_event, record))
    watcher = asyncio.create_task(_watch_child_stalls(parent, record))
    try:
        result = await run_child(parent, record.child, prompt, identity=record.identity, announce=False,
                                 conversation=record.messages or None)
        record.messages, record.output_text = result.messages, result.output_text
        record.status = record.child._last_run_status
    except asyncio.CancelledError:
        record.status, record.output_text = "cancelled", "Child cancelled"
        raise
    except Exception as exc:
        record.status, record.output_text = "failed", str(exc)
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
        unsubscribe()
        record.finished_at, record.current_tool = time.monotonic(), ""
        await report_child(parent, record, f"Subagent {record.label} ({record.child_id}) {record.status}.\n"
                                           f"{record.output_text}",
                           event="finished", wake=record.status != "cancelled")


def _is_stallable(record: ChildTask) -> bool:
    if not record.current_tool:
        return False
    if record.is_stallable_tool is None:
        return True
    return bool(record.is_stallable_tool(record.current_tool))
