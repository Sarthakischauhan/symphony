"""Runs that outlive the process.

A ``DurableRunBackend`` keeps every run in a ``SQLiteRunStore``. A worker takes a run by
leasing it, renews the lease while it works, and writes under a fence number, so a run
belongs to one worker at a time. When a worker dies its lease runs out and any backend
on the same file continues the run from its last saved step, on the same run id.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from dataclasses import replace
from typing import Any, AsyncIterator, Optional

from core_ai.providers.http import is_retryable

from core_harness import (
    Answer,
    Checkpoint,
    ControlPlaneEvent,
    CoreHarness,
    HarnessCancelled,
    HarnessLimitExceeded,
    HumanInteraction,
    Interrupt,
    SubagentAddon,
    Tool,
)
from core_server.models import RunStatus, RunSubmission
from core_server.runs.backend import RunExecutor
from core_server.runs.manager import FINISHED, TERMINAL_EVENTS, RootEventSink
from core_server.runs.store import Claim, LeaseLost, RunPersistence, SQLiteRunStore, StoredRun

logger = logging.getLogger(__name__)

SIGNAL_PATH = "/signals/"
MAX_WAIT_SECONDS = 365 * 24 * 3600
MAX_RETRY_DELAY = 60.0
CANCEL_WAIT_SECONDS = 5.0


class DurableRunBackend:
    def __init__(self, executor: RunExecutor, store: SQLiteRunStore, *, max_concurrent_runs: int = 64,
                 max_outstanding_runs: Optional[int] = 1024, max_attempts: int = 5,
                 poll_seconds: float = 0.25) -> None:
        self.executor = executor
        self.store = store
        self.owner = str(uuid.uuid4())
        self.max_concurrent_runs = max_concurrent_runs
        self.max_outstanding_runs = max_outstanding_runs
        self.max_attempts = max_attempts
        self.poll_seconds = poll_seconds
        self._harnesses: dict[str, CoreHarness] = {}
        self._tasks: dict[str, tuple[Claim, asyncio.Task[None]]] = {}
        self._news = asyncio.Event()
        self._dispatcher: Optional[asyncio.Task[None]] = None
        self._stopping = False

    async def start(self) -> None:
        """Begin taking runs, including the ones an earlier process left unfinished."""
        if self._dispatcher is None:
            self._stopping = False
            self._dispatcher = asyncio.create_task(self._dispatch(), name="core-server-durable-dispatcher")

    async def submit(self, submission: RunSubmission) -> StoredRun:
        await self.start()
        run = await asyncio.to_thread(self.store.insert, str(uuid.uuid4()), submission,
                                      max_outstanding=self.max_outstanding_runs)
        self._tell()
        return run

    async def get(self, run_id: str) -> StoredRun:
        return await asyncio.to_thread(self.store.get, run_id)

    async def events(self, run_id: str, *, after: int = 0) -> AsyncIterator[tuple[int, ControlPlaneEvent]]:
        cursor = max(after, 0)
        while True:
            news = self._news
            finished, events = await asyncio.to_thread(self.store.events, run_id, cursor)
            for cursor, event in events:
                yield cursor, event
            if finished:
                return
            if not events:
                await self._wait(news)

    async def cancel(self, run_id: str) -> StoredRun:
        run = await asyncio.to_thread(self.store.cancel, run_id)
        self._tell()
        if harness := self._harnesses.get(run_id):
            harness.submit(Interrupt("cancelled"))
        deadline = time.monotonic() + CANCEL_WAIT_SECONDS
        while run.status not in FINISHED and time.monotonic() < deadline:
            await self._wait(self._news)
            run = await self.get(run_id)
        return run

    async def answer(self, run_id: str, request_id: str, value: str) -> bool:
        harness = self._harnesses.get(run_id)
        return harness is not None and harness.submit(Answer(request_id=request_id, value=value))

    async def interrupt(self, run_id: str) -> bool:
        return (await self.get(run_id)).status not in FINISHED and (await self.cancel(run_id)).status == "cancelled"

    async def signal(self, token: str, payload: str) -> bool:
        delivered = await asyncio.to_thread(self.store.signal, token, payload)
        self._tell()
        return delivered

    async def shutdown(self) -> None:
        """Stop working and hand unfinished runs back. Whoever opens the store next continues them."""
        if self._dispatcher is not None:
            self._stopping = True
            self._tell()
            await self._dispatcher
            self._dispatcher = None
        active = list(self._tasks.values())
        for claim, task in active:
            with contextlib.suppress(LeaseLost):
                await asyncio.to_thread(self.store.release, claim)
            task.cancel()
        await asyncio.gather(*(task for _, task in active), return_exceptions=True)

    async def _dispatch(self) -> None:
        while not self._stopping:
            news = self._news
            try:
                while not self._stopping and len(self._tasks) < self.max_concurrent_runs:
                    claim = await asyncio.to_thread(self.store.claim, self.owner)
                    if claim is None:
                        break
                    task = asyncio.create_task(self._work(claim), name=f"core-server-run:{claim.run.run_id}")
                    self._tasks[claim.run.run_id] = claim, task
            except Exception:
                logger.exception("Could not look for runs to start")
            await self._wait(news)

    async def _work(self, claim: Claim) -> None:
        run_id = claim.run.run_id
        heartbeat = asyncio.create_task(self._heartbeat(claim, asyncio.current_task()))
        try:
            await self._execute(claim)
        except LeaseLost:
            logger.warning("Run %s continues on another worker", run_id)
        except asyncio.CancelledError:
            logger.info("Run %s stopped here and will be continued", run_id)
        except Exception:
            logger.exception("Run %s could not be saved; it will be continued when its lease runs out", run_id)
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            self._harnesses.pop(run_id, None)
            self._tasks.pop(run_id, None)
            self._tell()

    async def _heartbeat(self, claim: Claim, work: Any) -> None:
        while True:
            await asyncio.sleep(self.store.lease_seconds / 3)
            try:
                cancel = await asyncio.to_thread(self.store.renew, claim)
            except LeaseLost:
                work.cancel()
                return
            except Exception:
                logger.exception("Could not renew the lease of run %s", claim.run.run_id)
                continue
            harness = self._harnesses.get(claim.run.run_id)
            if cancel and harness is not None:
                harness.submit(Interrupt("cancelled"))

    async def _execute(self, claim: Claim) -> None:
        run = claim.run
        if run.attempts > self.max_attempts:
            message = f"Stopped after {self.max_attempts} restarts or retries"
            await self._finish(claim, "failed", ControlPlaneEvent.typed("run_failed", {"message": message}), message)
            return
        persistence = RunPersistence(self.store, claim)
        checkpoint = await persistence.load_checkpoint(session_id=run.context.session_id)
        if claim.input is None and checkpoint is not None and checkpoint.status in {"completed", "paused", "cancelled"}:
            await self._finish_saved(claim, checkpoint)
            return
        sink = DurableEventSink(self, claim)
        sink.interaction = HumanInteraction(sink)
        config = self.executor.config
        harness = self.executor.build(run.run_id, RunSubmission(run.context, run.request), sink, config=replace(
            config, persistence=persistence, tools=[*config.tools, *_wait_tools(self.store, claim)]))
        for addon in harness.addons:
            if isinstance(addon, SubagentAddon):
                addon.exclude_tools = (*addon.exclude_tools, "wait_for_signal", "set_timer")
        self._harnesses[run.run_id] = harness
        if claim.reason != "start":
            await sink.deliver("run_resumed", {"reason": claim.reason, "attempt": run.attempts})
        error: Optional[Exception] = None
        try:
            if claim.input is None:
                await harness.recover()
            else:
                history = checkpoint.messages if checkpoint is not None else []
                await harness.run(claim.input, session_id=run.context.session_id, conversation=(
                    run.request.conversation if claim.input == run.request.message and run.request.conversation
                    else history))
        except LeaseLost:
            raise
        except Exception as exc:
            error = exc
        await self._settle(claim, sink, error)

    async def _settle(self, claim: Claim, sink: DurableEventSink, error: Optional[Exception]) -> None:
        attempts = claim.run.attempts
        if error is not None and is_retryable(error) and attempts < self.max_attempts:
            delay = min(MAX_RETRY_DELAY, 2.0 ** attempts)
            await sink.deliver("run_retry_scheduled", {"attempt": attempts + 1, "delay_seconds": delay,
                                                       "message": str(error) or type(error).__name__})
            await asyncio.to_thread(self.store.retry, claim, delay=delay, error=str(error) or type(error).__name__)
            return
        status: RunStatus = "completed"
        if isinstance(error, HarnessCancelled):
            status = "cancelled"
        elif error is not None:
            status = "failed"
            log = logger.warning if isinstance(error, HarnessLimitExceeded) else logger.error
            log("Harness run %s failed: %s", claim.run.run_id, error)
        message = (str(error) or type(error).__name__) if status == "failed" else None
        event = sink.ending or ControlPlaneEvent.typed(f"run_{status}", {} if message is None else {"message": message})
        await self._finish(claim, status, event, message)

    async def _finish_saved(self, claim: Claim, checkpoint: Checkpoint) -> None:
        """The harness ended the run, and the worker died before it could say so."""
        status: RunStatus = "cancelled" if checkpoint.status == "cancelled" else "completed"
        await self._finish(claim, status, ControlPlaneEvent.typed(f"run_{status}", {
            "turn": checkpoint.turn, "usage": checkpoint.usage.model_dump(),
            "output_text": checkpoint.metadata.get("output_text") or ""}), None)

    async def _finish(self, claim: Claim, status: RunStatus, event: ControlPlaneEvent, error: Optional[str]) -> None:
        await asyncio.to_thread(self.store.finish, claim, status, event, error=error)

    def _tell(self) -> None:
        news, self._news = self._news, asyncio.Event()
        news.set()

    async def _wait(self, news: asyncio.Event) -> None:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(self.poll_seconds):
                await news.wait()


class DurableEventSink(RootEventSink):
    """Stores events as they happen. The run's own final event is held, and stored together with its final status."""

    def __init__(self, backend: DurableRunBackend, claim: Claim) -> None:
        super().__init__()
        self.backend = backend
        self.claim = claim
        self.ending: Optional[ControlPlaneEvent] = None

    async def deliver(self, event_type: str, payload: dict[str, Any]) -> None:
        event = ControlPlaneEvent.typed(event_type, payload)
        if self.from_root(event_type, payload) and event_type in TERMINAL_EVENTS:
            self.ending = event
            return
        await asyncio.to_thread(self.backend.store.append_event, self.claim, event)
        self.backend._tell()


def _wait_tools(store: SQLiteRunStore, claim: Claim) -> list[Tool]:
    async def wait_for_signal(name: str, timeout_seconds: float = 0) -> str:
        due_at = time.time() + min(timeout_seconds, MAX_WAIT_SECONDS) if timeout_seconds > 0 else None
        wait = await asyncio.to_thread(store.open_wait, claim, name, "signal", due_at)
        return (f"Waiting for {name}. Whoever sends an HTTP POST to {SIGNAL_PATH}{wait.token} on this server continues "
                "this run, once. The path is a secret: give it only to the system that should reply. When you have "
                "nothing else to do, end your turn. The reply arrives as your next message.")

    async def set_timer(name: str, seconds: float) -> str:
        if seconds <= 0:
            raise ValueError("seconds must be positive")
        wait = await asyncio.to_thread(store.open_wait, claim, name, "timer",
                                       time.time() + min(seconds, MAX_WAIT_SECONDS))
        left = max(0.0, (wait.due_at or 0.0) - time.time())
        return (f"Timer {name} finishes in {left:.0f} seconds. When you have nothing else to do, end your turn. "
                "You are continued when it finishes.")

    return [
        Tool(wait_for_signal, replay_safe=True, description=(
            "Pause this run until an outside system replies, for example a CI job or a person's review. Returns a "
            "one-time path to give that system. timeout_seconds is an optional deadline; 0 waits without one.")),
        Tool(set_timer, replay_safe=True, description=(
            "Continue this run after some seconds, even if the server restarts in between. Use it to check on "
            "something later instead of sleeping.")),
    ]
