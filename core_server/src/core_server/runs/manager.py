from __future__ import annotations

import asyncio
import time
import uuid
from collections import deque
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Optional

from core_harness import ControlPlaneEvent, EventSink
from core_server.models import RunContext, RunStatus, RunStatusResponse
from core_server.runs.protocols import RunCapacityError, RunNotFoundError

RunCoroutine = Callable[[str, EventSink], Awaitable[None]]
FINISHED = {"completed", "failed", "cancelled"}
TERMINAL_EVENTS: dict[str, RunStatus] = {"run_completed": "completed", "run_failed": "failed",
                                         "run_cancelled": "cancelled", "run_limit_exceeded": "failed"}


@dataclass
class RunRecord:
    run_id: str
    context: RunContext
    status: RunStatus = "queued"
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    error: Optional[str] = None
    events: list[ControlPlaneEvent] = field(default_factory=list)
    task: Optional[asyncio.Task[None]] = None
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)

    def response(self) -> RunStatusResponse:
        return RunStatusResponse(run_id=self.run_id, session_id=self.context.session_id, status=self.status,
                                 created_at=self.created_at, started_at=self.started_at,
                                 finished_at=self.finished_at, error=self.error)

    def finish(self, status: RunStatus, error: Optional[str] = None) -> None:
        self.status, self.error, self.finished_at = status, error, time.time()


class RootEventSink(EventSink):
    """Tells the events of a run's own agent from those of its subagents."""

    def __init__(self) -> None:
        super().__init__()
        self.root_agent_id: Any = None
        self._root_known = False

    def from_root(self, event_type: str, payload: dict[str, Any]) -> bool:
        if payload.get("parent_id"):
            return False
        agent_id = payload.get("agent_id")
        if event_type == "run_started" and agent_id is not None and not self._root_known:
            self.root_agent_id, self._root_known = agent_id, True
        return agent_id == self.root_agent_id if self._root_known else agent_id is None


class ManagedEventSink(RootEventSink):
    def __init__(self, record: RunRecord) -> None:
        super().__init__()
        self.record = record
        self.terminal_status: Optional[RunStatus] = None
        self.terminal_error: Optional[str] = None

    async def deliver(self, event_type: str, payload: dict[str, Any]) -> None:
        async with self.record.condition:
            self.record.events.append(ControlPlaneEvent.typed(event_type, payload))
            status = TERMINAL_EVENTS.get(event_type)
            if self.from_root(event_type, payload) and status is not None:
                self.terminal_status = status
                if status == "failed":
                    self.terminal_error = str(payload.get("message") or "run failed")
            self.record.condition.notify_all()


class RunManager:
    def __init__(self, *, max_concurrent_runs: int | None = 64, max_outstanding_runs: int | None = 1024,
                 max_finished_runs: int | None = 1024) -> None:
        for name, value in (("max_concurrent_runs", max_concurrent_runs),
                            ("max_outstanding_runs", max_outstanding_runs), ("max_finished_runs", max_finished_runs)):
            if value is not None and value <= 0:
                raise ValueError(f"{name} must be positive or None")
        self._runs: dict[str, RunRecord] = {}
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._finished: deque[str] = deque()
        self._max_finished_runs = max_finished_runs
        self._max_outstanding_runs = max_outstanding_runs
        self._lock = asyncio.Lock()
        self._run_slots = asyncio.Semaphore(max_concurrent_runs) if max_concurrent_runs is not None else None

    async def start(self, context: RunContext, run: RunCoroutine) -> RunRecord:
        record = RunRecord(run_id=str(uuid.uuid4()), context=context)
        async with self._lock:
            outstanding = sum(item.status in {"queued", "running"} for item in self._runs.values())
            if self._max_outstanding_runs is not None and outstanding >= self._max_outstanding_runs:
                raise RunCapacityError("run capacity is full")
            self._runs[record.run_id] = record
            session_lock = self._session_locks.setdefault(context.session_id, asyncio.Lock())
            record.task = asyncio.create_task(self._execute(record, session_lock, run),
                                              name=f"core-server-run:{record.run_id}")
        return record

    async def get(self, run_id: str) -> RunRecord:
        async with self._lock:
            record = self._runs.get(run_id)
        if record is None:
            raise RunNotFoundError(run_id)
        return record

    async def cancel(self, run_id: str) -> RunRecord:
        record = await self.get(run_id)
        if record.task is not None and not record.task.done():
            record.task.cancel()
            try:
                await record.task
            except asyncio.CancelledError:
                pass
            await self._finish_unstarted(record)
        return record

    async def events(self, run_id: str, *, after: int = 0) -> AsyncIterator[tuple[int, ControlPlaneEvent]]:
        record = await self.get(run_id)
        cursor = max(after, 0)
        while True:
            async with record.condition:
                await record.condition.wait_for(lambda: cursor < len(record.events) or record.status in FINISHED)
                available = list(enumerate(record.events[cursor:], start=cursor + 1))
                terminal = record.status in FINISHED
            for cursor, event in available:
                yield cursor, event
            if terminal and cursor >= len(record.events):
                return

    async def shutdown(self) -> None:
        async with self._lock:
            active = [record for record in self._runs.values() if record.task is not None and not record.task.done()]
        for record in active:
            record.task.cancel()
        await asyncio.gather(*(record.task for record in active), return_exceptions=True)
        for record in active:
            await self._finish_unstarted(record)

    async def _execute(self, record: RunRecord, session_lock: asyncio.Lock, run: RunCoroutine) -> None:
        try:
            async with session_lock, self._run_slots or nullcontext():
                record.status, record.started_at = "running", time.time()
                sink = ManagedEventSink(record)
                await run(record.run_id, sink)
                if record.status == "running":
                    record.finish(sink.terminal_status or "completed", sink.terminal_error)
        except asyncio.CancelledError:
            if record.status not in FINISHED:
                record.finish("cancelled")
            raise
        except Exception as exc:
            record.finish("failed", str(exc) or type(exc).__name__)
        finally:
            self._retire(record)
            async with record.condition:
                record.condition.notify_all()

    async def _finish_unstarted(self, record: RunRecord) -> None:
        if record.status != "queued":
            return
        record.finish("cancelled")
        self._retire(record)
        async with record.condition:
            record.condition.notify_all()

    def _retire(self, record: RunRecord) -> None:
        session_id = record.context.session_id
        if not any(item.context.session_id == session_id and item.status in {"queued", "running"}
                   for item in self._runs.values()):
            self._session_locks.pop(session_id, None)
        self._finished.append(record.run_id)
        while self._max_finished_runs is not None and len(self._finished) > self._max_finished_runs:
            self._runs.pop(self._finished.popleft(), None)
