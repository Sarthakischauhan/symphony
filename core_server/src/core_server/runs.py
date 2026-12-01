"""Runs that outlive the HTTP request: scheduling, replayable events, and live control.

``RunManager`` owns run tasks and their event logs. ``RunExecutor`` builds and
runs one harness. ``InProcessRunBackend`` joins them and is the default
``RunBackend``; applications may supply their own (for example a queue).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Optional, Protocol, runtime_checkable

from core_harness import (Answer, ControlPlaneEvent, CoreHarness, EventSink, HarnessCancelled, HarnessLimitExceeded,
                          HumanInteraction, Interrupt)

from core_server.config import RunContext, RunStatus, RunStatusResponse, RunSubmission, ServerConfig

logger = logging.getLogger(__name__)

RunCoroutine = Callable[[str, EventSink], Awaitable[None]]
FINISHED = {"completed", "failed", "cancelled"}
_TERMINAL_EVENTS: dict[str, RunStatus] = {"run_completed": "completed", "run_failed": "failed",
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


class RunState(Protocol):
    """Read-only run state the router needs for responses and authorization."""

    run_id: str
    context: RunContext
    status: RunStatus

    def response(self) -> RunStatusResponse: ...


class RunBackend(Protocol):
    """Storage and scheduling behind the router."""

    async def submit(self, submission: RunSubmission) -> RunState:
        """Accept the request or raise ``RunCapacityError``."""
        ...

    async def get(self, run_id: str) -> RunState: ...

    def events(self, run_id: str, *, after: int = 0) -> AsyncIterator[tuple[int, ControlPlaneEvent]]:
        """Replay events after the given one-based ordinal, then follow live ones."""
        ...

    async def cancel(self, run_id: str) -> RunState: ...

    async def shutdown(self) -> None: ...


@runtime_checkable
class RunControl(Protocol):
    """Optional live-run operations. The router adds ``/answer`` and ``/interrupt`` only for these backends."""

    async def answer(self, run_id: str, request_id: str, value: str) -> bool:
        """Answer the run's open question. False when none has ``request_id``."""
        ...

    async def interrupt(self, run_id: str) -> bool:
        """Stop the active turn, or cancel a queued run. False once it has finished."""
        ...


class RunCapacityError(Exception):
    """The backend has reached its run capacity."""


class RunNotFoundError(KeyError):
    pass


class ManagedEventSink(EventSink):
    """Append a run's events to its record; the root agent's terminal event sets the run status.

    The root is the ``agent_id`` of the first unparented ``run_started``.
    Subagent events (``parent_id`` set, or another agent) share the sink but
    never finish the run. Until the root is known, only an event with no
    ``agent_id`` counts as the root's.
    """

    def __init__(self, record: RunRecord) -> None:
        super().__init__()
        self.record = record
        self.root_agent_id: Any = None
        self._root_known = False
        self.terminal_status: Optional[RunStatus] = None
        self.terminal_error: Optional[str] = None

    def from_root(self, event_type: str, payload: dict[str, Any]) -> bool:
        if payload.get("parent_id"):
            return False
        agent_id = payload.get("agent_id")
        if event_type == "run_started" and agent_id is not None and not self._root_known:
            self.root_agent_id, self._root_known = agent_id, True
        return agent_id == self.root_agent_id if self._root_known else agent_id is None

    async def deliver(self, event_type: str, payload: dict[str, Any]) -> None:
        async with self.record.condition:
            self.record.events.append(ControlPlaneEvent.typed(event_type, payload))
            status = _TERMINAL_EVENTS.get(event_type)
            # from_root runs for every event: it learns the root from run_started.
            if self.from_root(event_type, payload) and status is not None:
                self.terminal_status = status
                if status == "failed":
                    self.terminal_error = str(payload.get("message") or "run failed")
            self.record.condition.notify_all()


class RunManager:
    """Run tasks one session at a time, bounded by concurrency and backlog limits.

    Finished runs stay readable until ``max_finished_runs`` newer runs have
    finished (``None`` keeps all). A session's lock is dropped once it has no
    queued or running run.
    """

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
        """A task cancelled before its first step never reaches ``_execute``'s cleanup; do it here."""
        if record.status != "queued":
            return
        record.finish("cancelled")
        self._retire(record)
        async with record.condition:
            record.condition.notify_all()

    def _retire(self, record: RunRecord) -> None:
        """Drop an idle session's lock and forget the oldest finished runs. Never awaits."""
        session_id = record.context.session_id
        if not any(item.context.session_id == session_id and item.status in {"queued", "running"}
                   for item in self._runs.values()):
            self._session_locks.pop(session_id, None)
        self._finished.append(record.run_id)
        while self._max_finished_runs is not None and len(self._finished) > self._max_finished_runs:
            self._runs.pop(self._finished.popleft(), None)


def parse_last_event_id(value: Optional[str], run_id: str) -> int:
    """The ordinal from a ``<run_id>:<ordinal>`` SSE id, or 0."""
    event_run_id, separator, ordinal = (value or "").rpartition(":")
    if not separator or event_run_id != run_id:
        return 0
    try:
        return max(int(ordinal), 0)
    except ValueError:
        return 0


class RunExecutor:
    """Build and run one harness from a ``RunSubmission``; usable by queue workers too."""

    def __init__(self, config: ServerConfig) -> None:
        self.config = config

    async def execute(self, run_id: str, submission: RunSubmission, sink: EventSink) -> None:
        await self.run(self.build(run_id, submission, sink), run_id, submission)

    def build(self, run_id: str, submission: RunSubmission, sink: EventSink) -> CoreHarness:
        config, request, context = self.config, submission.request, submission.context
        return CoreHarness(
            registry=config.registry, model_id=request.model_id or config.model_id,
            system_prompt=config.system_prompt, config=config.to_harness_config(),
            reasoning_effort=request.reasoning_effort or config.reasoning_effort, tools=list(config.tools),
            sink=sink, session_id=context.session_id, agent_id=run_id,
            addons=config.addons_for_run(context) or None,
        )

    async def run(self, harness: CoreHarness, run_id: str, submission: RunSubmission) -> None:
        """Run to the terminal event. The harness has already reported any failure as an event."""
        try:
            await harness.run(submission.request.message, conversation=submission.request.conversation,
                              session_id=submission.context.session_id)
        except HarnessCancelled:
            logger.info("Harness run %s cancelled", run_id)
        except HarnessLimitExceeded as exc:
            logger.warning("Harness run %s limit exceeded: %s", run_id, exc)
        except Exception:
            logger.exception("Harness run %s failed", run_id)


class InProcessRunBackend:
    """Runs as local asyncio tasks. Also a ``RunControl``: questions wait for ``answer``."""

    def __init__(self, executor: RunExecutor, *, manager: RunManager | None = None) -> None:
        self.executor = executor
        self.manager = manager or RunManager()
        self._harnesses: dict[str, CoreHarness] = {}

    async def submit(self, submission: RunSubmission) -> RunRecord:
        async def execute(run_id: str, sink: EventSink) -> None:
            sink.interaction = HumanInteraction(sink)
            harness = self._harnesses[run_id] = self.executor.build(run_id, submission, sink)
            try:
                await self.executor.run(harness, run_id, submission)
            finally:
                del self._harnesses[run_id]

        return await self.manager.start(submission.context, execute)

    async def get(self, run_id: str) -> RunRecord:
        return await self.manager.get(run_id)

    async def events(self, run_id: str, *, after: int = 0) -> AsyncIterator[tuple[int, ControlPlaneEvent]]:
        async for event in self.manager.events(run_id, after=after):
            yield event

    async def cancel(self, run_id: str) -> RunRecord:
        return await self.manager.cancel(run_id)

    async def answer(self, run_id: str, request_id: str, value: str) -> bool:
        harness = self._harnesses.get(run_id)
        return harness is not None and harness.submit(Answer(request_id=request_id, value=value))

    async def interrupt(self, run_id: str) -> bool:
        harness = self._harnesses.get(run_id)
        if harness is not None:
            return harness.submit(Interrupt())
        if (await self.manager.get(run_id)).status != "queued":
            return False
        return (await self.manager.cancel(run_id)).status == "cancelled"

    async def shutdown(self) -> None:
        await self.manager.shutdown()
