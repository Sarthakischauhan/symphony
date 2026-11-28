"""core_server's run contract over one in-process ``CodingAgent`` per session.

Symphony Web opens a session (new or saved) as a :class:`LiveSession`: the
session's lease, its agent, the sink that receives the agent's events, and the
session's :class:`SessionStream`. :class:`CodingAgentBackend` is core_server's
``RunBackend`` and ``RunControl`` for those sessions. core_server's
``RunManager`` queues each session's runs behind one another, and its routes
start, answer and stop them.

Every event the agent emits reaches the session stream, including what a
background subagent emits after its parent's run has ended; the run in
progress also records it. The page renders the session stream. When a run
ends, the stream carries a ``done`` event with its status, as the stdio ``done``
frame did.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

from core_harness import Answer, ControlPlaneEvent, EventSink, HumanInteraction, Interrupt
from core_server import RunContext, RunManager, RunRequest, RunSubmission
from core_server.runs import RunRecord

from coding_agent.addons.persistence import JsonlPersistence, SessionLease, claim_session, sessions_dir
from coding_agent.addons.persistence.artifacts import safe_path, snapshot
from coding_agent.agent import CodingAgent, build_agent
from coding_agent.protocols.stdio import commands
from coding_agent.protocols.stdio.requests import session_records, switch_model
from coding_agent.protocols.stdio.transport import user_content
from coding_agent.widget_fields import EventFields

logger = logging.getLogger(__name__)

CLIENT = "web"
# The stream cursor recorded beside the session transcript (same pattern as cost.json).
CURSOR_FILE = "cursor.json"
# RunContext.metadata key for the image files a run sends with its prompt.
ATTACHMENTS = "attachments"
FINISHED = frozenset({"completed", "failed", "cancelled"})


class AgentStartError(RuntimeError):
    """A session's agent could not be built, usually for want of a configured provider."""


class RunError(RuntimeError):
    """A run's failure, named ``Type: message`` by the exception that ended it, as stdio named it."""


class StreamGone(LookupError):
    """A session stream no longer holds the events after the cursor asked for."""


class SessionStream:
    """A session's events, numbered from 1, kept from the start of its latest run.

    The page reads it from a cursor and gets every later event as it arrives.
    Events before the retained start are dropped on the next publish, or at
    once when a new run starts: the session's saved history holds them.
    """

    def __init__(self) -> None:
        self.events: list[ControlPlaneEvent] = []
        # The number of the first event in ``events``.
        self.first = 1
        # The first event number to keep; publish drops everything before it.
        self._keep = 1
        self.closed = False
        self._wake = asyncio.Event()

    @property
    def last(self) -> int:
        """The number of the newest event; 0 before the first."""
        return self.first + len(self.events) - 1

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        self.events.append(ControlPlaneEvent.typed(event_type, payload))
        self.trim(self._keep - 1)
        self._wake.set()
        self._wake = asyncio.Event()

    def keep_after(self, through: int) -> None:
        """Drop events through ``through`` on the next publish, not before."""
        self._keep = max(self._keep, through + 1)

    def trim(self, through: int) -> None:
        """Drop the events numbered up to ``through``, and keep doing so on later publishes."""
        self.keep_after(through)
        drop = min(max(through - self.first + 1, 0), len(self.events))
        del self.events[:drop]
        self.first += drop

    def close(self) -> None:
        """End every reader once it has what was published."""
        self.closed = True
        self._wake.set()

    def read(self, after: int) -> AsyncIterator[tuple[int, ControlPlaneEvent]]:
        """Every event after number ``after``, then each new one, until the stream closes.

        ``StreamGone`` at once when ``after`` is not a cursor this stream can
        continue from; a reader that later falls behind a trim simply ends.
        """
        if not self.first - 1 <= after <= self.last:
            raise StreamGone(after)
        return self._follow(after)

    async def _follow(self, after: int) -> AsyncIterator[tuple[int, ControlPlaneEvent]]:
        while True:
            wake = self._wake
            while after < self.last:
                if after < self.first - 1:
                    return
                after += 1
                yield after, self.events[after - self.first]
            if after < self.first - 1 or self.closed:
                return
            await wake.wait()


class SessionSink(EventSink):
    """One agent's sink: the widget fields on every event, to the session stream and the run in progress.

    Questions wait for a person (``HumanInteraction``), who answers through
    ``CodingAgentBackend.answer``. After each publish, the stream cursor is
    recorded beside the session transcript: the saved events up to
    ``saved`` cover the stream through ``cursor``, and the live buffer
    serves only later ids.
    """

    def __init__(self, store: JsonlPersistence | None = None, session_id: str = "") -> None:
        super().__init__()
        self.interaction = HumanInteraction(self)
        self.fields = EventFields()
        self.stream = SessionStream()
        self.run: EventSink | None = None
        self.store = store
        self.session_id = session_id
        # The committed boundary: stream seq ``cursor`` and the number of
        # saved journal events that belong to it. Until the first record,
        # the whole saved transcript is history and the stream starts empty.
        self.cursor = 0
        self.saved = 0
        self._recorded = False
        if store is not None and session_id:
            self._restore()

    def _cursor_path(self) -> Path:
        return safe_path(self.store.session_dir(self.session_id), CURSOR_FILE)

    def _restore(self) -> None:
        path = self._cursor_path()
        if not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"session stream cursor unreadable: {self.session_id}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("cursor"), int) or not isinstance(data.get("event_count"), int):
            raise ValueError(f"session stream cursor unreadable: {self.session_id}")
        if data["cursor"] < 0 or data["event_count"] < 0:
            raise ValueError(f"session stream cursor unreadable: {self.session_id}")
        self.cursor = data["cursor"]
        self.saved = data["event_count"]
        self._recorded = True
        # This process's stream continues from the recorded id.
        self.stream.first = self.cursor + 1
        self.stream._keep = self.cursor + 1

    def bound(self, events: list) -> list:
        """The saved events that belong to this sink's committed cursor."""
        return events[: self.saved] if self._recorded else events

    async def record(self, *, events: int | None = None) -> None:
        """Remember that the saved transcript covers the stream through ``last``.

        ``events`` is the number of journal events that belong to that cursor.
        When omitted, the current count is kept, as after a ``done`` that is
        not journaled. The in-memory boundary is updated before any await.
        """
        if events is not None:
            self.saved = events
        self.cursor = self.stream.last
        self._recorded = True
        if self.store is not None and self.session_id:
            await asyncio.to_thread(
                snapshot, self._cursor_path(), {"cursor": self.cursor, "event_count": self.saved}
            )

    async def deliver(self, event_type: str, payload: dict[str, Any]) -> None:
        saved = self.saved
        if self.store is not None and self.session_id:
            # Persist happens before deliver, so the journal already has this event.
            saved = len(await self.store.load_events(session_id=self.session_id))
        target = self.run
        for name, body in self.fields.apply(event_type, payload):
            self.stream.publish(name, body)
            if target is not None:
                await target.deliver(name, body)
        await self.record(events=saved)


class LiveSession:
    """A session this server holds: its lease, agent and sink, and the history the page starts from."""

    def __init__(self, lease: SessionLease, agent: CodingAgent, sink: SessionSink, store: JsonlPersistence) -> None:
        self.lease = lease
        self.agent = agent
        self.sink = sink
        self.store = store
        # The run in progress, and the saved history and stream cursor when it started.
        self.running = ""
        self.history: dict[str, object] = {}
        self.since = 0

    async def view(self) -> dict[str, object]:
        """The history to render and the stream cursor to follow from.

        During a run that is the history when it started and its events since;
        otherwise the saved history now. The recorded cursor is the boundary:
        the saved transcript covers everything through that id, and the live
        stream serves only later ones.
        """
        if self.running:
            return {**self.history, "cursor": self.since, "running": self.running}
        records = await session_records(self.store, self.lease.session_id)
        return {
            **records,
            "events": self.sink.bound(records["events"]),
            "cursor": self.sink.cursor,
            "running": "",
        }

    async def run(self, run_id: str, request: RunRequest, attachments: Sequence[str], target: EventSink) -> None:
        """One prompt: a slash command without the model, or an agent turn."""
        agent, sink = self.agent, self.sink
        self.since = sink.cursor
        records = await session_records(self.store, self.lease.session_id)
        self.history = {**records, "events": sink.bound(records["events"])}
        sink.stream.trim(self.since)
        sink.run, self.running = target, run_id
        try:
            if request.model_id and request.model_id != agent.harness.model_id:
                switch_model(agent, request.model_id)
            if request.reasoning_effort is not None:
                commands.apply_effort(agent, request.reasoning_effort)
            command = commands.slash_command(agent, request.message)
            if command is not None:
                if attachments:
                    raise ValueError("Slash commands do not accept image attachments")
                await sink.emit("text_delta", {"delta": await commands.execute(agent, command)})
                return
            await agent.run(user_content(request.message, attachments))
        except Exception as exc:
            raise RunError(f"{type(exc).__name__}: {exc}") from exc
        finally:
            sink.run, self.running = None, ""


class CodingAgentBackend:
    """``RunBackend`` and ``RunControl`` for the sessions Symphony Web holds."""

    def __init__(self, workspace: Path, model: str | None = None, *, manager: RunManager | None = None) -> None:
        self.workspace = workspace
        self.model = model
        self.manager = manager or RunManager()
        self.sessions: dict[str, LiveSession] = {}
        # The web client's sessions, read for history.
        self.store = JsonlPersistence(sessions_dir(workspace, client=CLIENT))
        self.store.client = CLIENT
        self._opening = asyncio.Lock()
        self._closed = False
        # Tasks that put each run's end on its session stream.
        self._watchers: set[asyncio.Task[None]] = set()

    async def open(self, session_id: str | None = None, model: str | None = None) -> LiveSession:
        """Hold ``session_id`` (a new session when None) with its own agent.

        A session this server already holds is returned as it is; the model a
        prompt names applies when that run starts. ``RuntimeError`` when
        another process holds the session, ``AgentStartError`` when its agent
        cannot start.
        """
        async with self._opening:
            if self._closed:
                raise RuntimeError("Web server is shutting down")
            if session_id is not None and session_id in self.sessions:
                return self.sessions[session_id]
            sid = session_id or str(uuid.uuid4())
            lease = claim_session(sid, workspace=self.workspace, kind=CLIENT, model_id=model or self.model or "")
            try:
                sink = SessionSink(self.store, sid)
                agent = await asyncio.to_thread(self._build, sid, model or self.model, sink)
            except BaseException:
                lease.release()
                raise
            live = LiveSession(lease, agent, sink, self.store)
            self.sessions[sid] = live
            return live

    def _build(self, session_id: str, model: str | None, sink: SessionSink) -> CodingAgent:
        try:
            agent = build_agent(
                workspace=self.workspace, model_id=model, session_id=session_id, sink=sink, client=CLIENT
            )
        except Exception as exc:
            raise AgentStartError(
                f"Agent failed to start ({type(exc).__name__}: {exc}); check provider configuration"
            ) from exc
        commands.load_state(agent)
        sink.fields.bind(agent)
        return agent

    async def submit(self, submission: RunSubmission) -> RunRecord:
        live = self.sessions[submission.context.session_id]
        attachments = [str(path) for path in submission.context.metadata.get(ATTACHMENTS, ())]

        async def execute(run_id: str, sink: EventSink) -> None:
            await live.run(run_id, submission.request, attachments, sink)

        record = await self.manager.start(submission.context, execute)
        watcher = asyncio.create_task(self._announce_end(live, record))
        self._watchers.add(watcher)
        watcher.add_done_callback(self._watchers.discard)
        return record

    async def _announce_end(self, live: LiveSession, record: RunRecord) -> None:
        """Put the run's end on its session stream once its status is final."""
        async with record.condition:
            await record.condition.wait_for(lambda: record.status in FINISHED)
        live.sink.stream.publish(
            "done", {"run_id": record.run_id, "status": record.status, "error": record.error}
        )
        # The saved history has this run; drop it on the next publish, not now,
        # so a view can still tell an unpublished tail from a trimmed run.
        live.sink.stream.keep_after(live.sink.stream.last)
        await live.sink.record()

    async def get(self, run_id: str) -> RunRecord:
        return await self.manager.get(run_id)

    async def events(self, run_id: str, *, after: int = 0) -> AsyncIterator[tuple[int, ControlPlaneEvent]]:
        async for event in self.manager.events(run_id, after=after):
            yield event

    async def cancel(self, run_id: str) -> RunRecord:
        return await self.manager.cancel(run_id)

    def _running(self, run_id: str) -> LiveSession | None:
        return next((live for live in self.sessions.values() if live.running == run_id), None)

    async def answer(self, run_id: str, request_id: str, value: str) -> bool:
        """Answer the open question ``request_id`` of a running run; False when none has that id."""
        live = self._running(run_id)
        return live is not None and live.agent.harness.submit(Answer(request_id=request_id, value=value))

    async def interrupt(self, run_id: str) -> bool:
        """Stop the run's turn, or its slash command, or cancel it while queued. False once it has finished."""
        live = self._running(run_id)
        if live is not None and live.agent.harness.submit(Interrupt()):
            return True
        record = await self.manager.get(run_id)
        if record.status not in {"queued", "running"}:
            return False
        # A slash command runs outside the harness, so its task is cancelled instead.
        return (await self.manager.cancel(run_id)).status == "cancelled"

    def close_streams(self) -> None:
        """End every session stream so uvicorn can stop without waiting on open readers."""
        for live in self.sessions.values():
            live.sink.stream.close()

    async def shutdown(self) -> None:
        """Stop every run, then shut each session's agent down and release its lease.

        One agent failing to shut down is logged and does not keep the others
        running or their sessions held.
        """
        self.close_streams()
        async with self._opening:
            self._closed = True
        await self.manager.shutdown()
        if self._watchers:
            await asyncio.gather(*tuple(self._watchers), return_exceptions=True)
        for sid, live in list(self.sessions.items()):
            try:
                await live.agent.harness.shutdown_children()
                await live.agent.shutdown()
            except Exception:
                logger.exception("Session %s did not shut down cleanly", sid)
            finally:
                live.lease.release()
                live.sink.stream.close()
        self.sessions.clear()


def run_context(session_id: str, attachments: Sequence[str] = ()) -> RunContext:
    """The context of a run on a session this server holds, with its staged images."""
    return RunContext(session_id=session_id, metadata={ATTACHMENTS: tuple(attachments)} if attachments else {})


__all__ = [
    "AgentStartError",
    "CLIENT",
    "CodingAgentBackend",
    "LiveSession",
    "RunError",
    "SessionSink",
    "SessionStream",
    "StreamGone",
    "run_context",
]
