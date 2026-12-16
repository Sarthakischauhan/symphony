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
import logging
import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any, Optional

from core_harness import Answer, ControlPlaneEvent, EventSink, HarnessCancelled, Interrupt
from core_server import RunContext, RunManager, RunRequest, RunSubmission
from core_server.runs import RunRecord

from coding_agent.addons.persistence.jsonl import JsonlPersistence, sessions_dir
from coding_agent.addons.persistence.active import SessionLease, claim_session
from coding_agent.agent import CodingAgent, build_agent
from coding_agent.protocols import commands
from coding_agent.protocols.requests import session_records, switch_model
from coding_agent.protocols.stdio import user_content
from coding_agent.web.stream import SessionSink

logger = logging.getLogger(__name__)

CLIENT = "web"
# RunContext.metadata key for the image files a run sends with its prompt.
ATTACHMENTS = "attachments"
FINISHED = frozenset({"completed", "failed", "cancelled"})


class AgentStartError(RuntimeError):
    """A session's agent could not be built, usually for want of a configured provider."""


class RunError(RuntimeError):
    """A run's failure, named ``Type: message`` by the exception that ended it, as stdio named it."""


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
        otherwise the saved history now. The cursor is read first: the saved
        transcript covers everything through that id, and the live stream
        serves only later ``<session>:<hold>:<n>`` ones.
        """
        if self.running:
            return {**self.history, "cursor": self.since, "hold": self.sink.stream.hold, "running": self.running}
        cursor, saved = self.sink.cursor, self.sink.saved
        records = await session_records(self.store, self.lease.session_id)
        return {**records, "events": records["events"][:saved], "cursor": cursor, "hold": self.sink.stream.hold, "running": ""}

    async def run(self, run_id: str, request: RunRequest, attachments: Sequence[str], target: EventSink) -> None:
        """One prompt: a slash command without the model, or an agent turn."""
        agent, sink = self.agent, self.sink
        self.since, saved = sink.cursor, sink.saved
        records = await session_records(self.store, self.lease.session_id)
        self.history = {**records, "events": records["events"][:saved]}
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
        except HarnessCancelled:
            # The harness put run_cancelled on the run first; RunManager records
            # the run as cancelled from that, as it does for a finished turn.
            return
        except Exception as exc:
            raise RunError(f"{type(exc).__name__}: {exc}") from exc
        finally:
            sink.run, self.running = None, ""


class CodingAgentBackend:
    """``RunBackend`` and ``RunControl`` for the sessions Symphony Web holds."""

    def __init__(
        self, workspace: Path, model: str | None = None, *, manager: RunManager | None = None, client: str = CLIENT,
        options: Optional[dict[str, Any]] = None,
    ) -> None:
        self.workspace = workspace
        # Whose sessions these are: ``web`` for the browser, ``tui`` for the terminal client.
        self.client = client
        # This launch's agent options (``symphony --profile/--unattended/--learn/--no-learning``).
        self.options = dict(options or {})
        self.model = model
        self.manager = manager or RunManager()
        self.sessions: dict[str, LiveSession] = {}
        # The web client's sessions, read for history.
        self.store = JsonlPersistence(sessions_dir(client=client))
        self.store.client = client
        self._opening = asyncio.Lock()
        self.before_open = None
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
            if self.before_open is not None:
                await self.before_open()
            if self._closed:
                raise RuntimeError("Web server is shutting down")
            if session_id is not None and session_id in self.sessions:
                return self.sessions[session_id]
            sid = session_id or str(uuid.uuid4())
            lease = claim_session(sid, workspace=self.workspace, kind=self.client, model_id=model or self.model or "")
            try:
                sink = SessionSink(sid)
                sink.saved = len(await self.store.load_events(session_id=sid))
                agent = await asyncio.to_thread(self._build, sid, model or self.model, sink)
            except BaseException:
                lease.release()
                raise
            live = LiveSession(lease, agent, sink, self.store)
            self.sessions[sid] = live
            return live

    def _build(self, session_id: str, model: str | None, sink: SessionSink) -> CodingAgent:
        try:
            config = None
            if self.options.get("unattended"):
                from coding_agent.config.config import ensure_spawn_settings

                config = ensure_spawn_settings(self.workspace, overrides={"unattended": True})
            agent = build_agent(
                workspace=self.workspace, model_id=model, session_id=session_id, sink=sink, client=self.client,
                # Only the native terminal client draws generate_ui interfaces.
                generative_ui=self.client == "tui",
                config=config,
                enable_learning=self.options.get("enable_learning"),
                profile_name=self.options.get("profile_name"),
            )
        except Exception as exc:
            raise AgentStartError(
                f"Agent failed to start ({type(exc).__name__}: {exc}); check provider configuration"
            ) from exc
        commands.load_state(agent)
        sink.fields.bind(agent)
        # As the Textual app does: the session keeps the workspace it started in (for --resume, /session).
        remember = getattr(agent.session_store, "remember_workspace", None)
        if remember is not None and agent.session_id:
            remember(agent.session_id, self.workspace)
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
        await live.sink.end_run(record.run_id, record.status, record.error)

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
        # A client's interrupt is a person cancelling, reported as the TUI reports Esc.
        if live is not None and live.agent.harness.submit(Interrupt("user_cancel")):
            return True
        record = await self.manager.get(run_id)
        if record.status not in {"queued", "running"}:
            return False
        # A slash command runs outside the harness, so its task is cancelled instead.
        return (await self.manager.cancel(run_id)).status == "cancelled"

    async def close(self, session_id: str) -> bool:
        """Leave one session: stop its run and subagents, end its stream, shut its agent down and release it.

        False when this server does not hold it.
        """
        live = self.sessions.pop(session_id, None)
        if live is None:
            return False
        if live.running:
            await self.manager.cancel(live.running)
        live.sink.stream.close()
        try:
            await live.agent.harness.shutdown_children()
            live.agent.harness.drain_child_results()
            await live.agent.shutdown()
        except Exception:
            logger.exception("Session %s did not shut down cleanly", session_id)
        finally:
            live.lease.release()
        return True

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
    "run_context",
]
