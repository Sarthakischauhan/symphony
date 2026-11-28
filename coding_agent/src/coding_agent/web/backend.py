"""core_server's run contract over one in-process ``CodingAgent`` per session.

Symphony Web opens a session (new or saved) as a :class:`LiveSession`: the
session's lease, its agent, and the sink that hands the agent's events to the
run in progress. :class:`CodingAgentBackend` is core_server's ``RunBackend``
and ``RunControl`` for those sessions. core_server's ``RunManager`` queues each
session's runs behind one another, and its routes stream, answer and stop them.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

from core_harness import Answer, ControlPlaneEvent, EventSink, HumanInteraction, Interrupt
from core_server import RunContext, RunManager, RunRequest, RunSubmission
from core_server.runs import RunRecord

from coding_agent.addons.persistence import JsonlPersistence, SessionLease, claim_session, sessions_dir
from coding_agent.agent import CodingAgent, build_agent
from coding_agent.protocols.stdio import commands
from coding_agent.protocols.stdio.requests import session_records, switch_model
from coding_agent.protocols.stdio.transport import user_content
from coding_agent.widget_fields import EventFields

logger = logging.getLogger(__name__)

CLIENT = "web"
# A run's terminal events, as core_server's RunManager reads them.
TERMINAL_EVENTS = frozenset({"run_completed", "run_failed", "run_cancelled", "run_limit_exceeded"})
# RunContext.metadata key for the image files a run sends with its prompt.
ATTACHMENTS = "attachments"


class AgentStartError(RuntimeError):
    """A session's agent could not be built, usually for want of a configured provider."""


class SessionSink(EventSink):
    """One agent's sink: the widget fields on every event, delivered to the run in progress.

    Questions wait for a person (``HumanInteraction``), who answers through
    ``CodingAgentBackend.answer``.
    """

    def __init__(self) -> None:
        super().__init__()
        self.interaction = HumanInteraction(self)
        self.fields = EventFields()
        self.run: EventSink | None = None
        # The last terminal event the harness reported in the current run.
        self.finished = ""

    async def deliver(self, event_type: str, payload: dict[str, Any]) -> None:
        target = self.run
        if target is None:
            return
        if event_type in TERMINAL_EVENTS:
            self.finished = event_type
        for name, body in self.fields.apply(event_type, payload):
            await target.deliver(name, body)


class LiveSession:
    """A session this server holds: its lease, agent and sink, and the runs it started."""

    def __init__(self, lease: SessionLease, agent: CodingAgent, sink: SessionSink, baseline: dict[str, object]) -> None:
        self.lease = lease
        self.agent = agent
        self.sink = sink
        # The saved history when the session was opened; ``runs`` replays everything since.
        self.baseline = baseline
        self.runs: list[str] = []
        self.running = ""

    async def run(self, run_id: str, request: RunRequest, attachments: Sequence[str], target: EventSink) -> None:
        """One prompt: a slash command without the model, or an agent turn."""
        agent, sink = self.agent, self.sink
        sink.run, sink.finished, self.running = target, "", run_id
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
            try:
                await agent.run(user_content(request.message, attachments))
            except Exception:
                # The harness reports its own failures as terminal events first.
                if not sink.finished:
                    raise
                logger.info("Run %s ended with %s", run_id, sink.finished, exc_info=True)
        finally:
            sink.run, self.running = None, ""


class CodingAgentBackend:
    """``RunBackend`` and ``RunControl`` for the sessions Symphony Web holds."""

    def __init__(self, workspace: Path, model: str | None = None, *, manager: RunManager | None = None) -> None:
        self.workspace = workspace
        self.model = model
        self.manager = manager or RunManager()
        self.sessions: dict[str, LiveSession] = {}
        # The web client's sessions, read for those this server does not hold.
        self.store = JsonlPersistence(sessions_dir(workspace, client=CLIENT))
        self.store.client = CLIENT
        self._opening = asyncio.Lock()
        self._closed = False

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
                baseline = (
                    await session_records(self.store, sid)
                    if session_id is not None
                    else {"messages": [], "events": [], "children": []}
                )
                sink = SessionSink()
                agent = await asyncio.to_thread(self._build, sid, model or self.model, sink)
            except BaseException:
                lease.release()
                raise
            live = LiveSession(lease, agent, sink, baseline)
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
        live.runs.append(record.run_id)
        return record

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

    async def shutdown(self) -> None:
        async with self._opening:
            self._closed = True
        await self.manager.shutdown()
        for live in list(self.sessions.values()):
            try:
                await live.agent.harness.shutdown_children()
                await live.agent.shutdown()
            finally:
                live.lease.release()
        self.sessions.clear()


def run_context(session_id: str, attachments: Sequence[str] = ()) -> RunContext:
    """The context of a run on a session this server holds, with its staged images."""
    return RunContext(session_id=session_id, metadata={ATTACHMENTS: tuple(attachments)} if attachments else {})


__all__ = ["AgentStartError", "CLIENT", "CodingAgentBackend", "LiveSession", "SessionSink", "run_context"]
