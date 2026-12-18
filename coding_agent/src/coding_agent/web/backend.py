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
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from core_server.runs import RunCoroutine, RunRecord

from coding_agent.addons.approvals import ALLOW_ONCE, DENY, SINGLE_USE_CHOICES, matching_rule
from coding_agent.addons.persistence.active import SessionLease, claim_session
from coding_agent.addons.persistence.jsonl import JsonlPersistence, sessions_dir
from coding_agent.agent import CodingAgent, build_agent
from coding_agent.protocols import commands
from coding_agent.protocols.requests import session_records, session_summaries, switch_model
from coding_agent.protocols.stdio import user_content
from coding_agent.sandbox.changes import ChangesError, SessionDiff, session_diff
from coding_agent.sandbox.pull_requests import (
    GITHUB_TOOLS,
    GitHub,
    McpGitHub,
    PullRequestError,
    PullRequestPlan,
    plan_pull_request,
    publish_pull_request,
)
from coding_agent.sandbox.workspaces import LocalWorkspaces, SessionWorkspace, Workspaces
from coding_agent.web.stream import SessionSink
from core_harness import Answer, ControlPlaneEvent, EventSink, Interrupt
from core_server import RunContext, RunManager, RunRequest, RunSubmission

logger = logging.getLogger(__name__)

CLIENT = "web"
# RunContext.metadata key for the image files a run sends with its prompt.
ATTACHMENTS = "attachments"
FINISHED = frozenset({"completed", "failed", "cancelled"})
STATUSES = {"completed": "done", "failed": "failed", "cancelled": "stopped", "running": "stopped"}
TITLE_CHARS = 80
OpenWorkspaces = Callable[[JsonlPersistence], Workspaces]
OpenGitHub = Callable[[CodingAgent], GitHub]


class AgentStartError(RuntimeError):
    """A session's agent could not be built, usually for want of a configured provider."""


class SessionBusy(RuntimeError):
    pass


class PullRequestDenied(PullRequestError):
    pass


def mcp_github(agent: CodingAgent) -> GitHub:
    return McpGitHub(agent.mcp, agent.config.sandbox.github_server)


class RunError(RuntimeError):
    """A run's failure, named ``Type: message`` by the exception that ended it, as stdio named it."""


class LiveSession:
    """A session this server holds: its lease, agent and sink, and the history the page starts from."""

    def __init__(
        self,
        lease: SessionLease,
        agent: CodingAgent,
        sink: SessionSink,
        store: JsonlPersistence,
        workspace: SessionWorkspace,
    ) -> None:
        self.lease = lease
        self.workspace = workspace
        self.runs: set[str] = set()
        # Tasks that put each run's end on the stream and in the saved details.
        self.watchers: set[asyncio.Task[None]] = set()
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
        async with self.turn(run_id, target):
            try:
                if request.model_id and request.model_id != agent.harness.model_id:
                    switch_model(agent, request.model_id)
                if request.reasoning_effort is not None:
                    commands.apply_effort(agent, request.reasoning_effort)
                await self.remember(status="running", model=agent.harness.model_id, **self.workspace.details())
                command = commands.slash_command(agent, request.message)
                if command is not None:
                    if attachments:
                        raise ValueError("Slash commands do not accept image attachments")
                    await sink.emit("text_delta", {"delta": await commands.execute(agent, command)})
                    return
                await agent.run(user_content(request.message, attachments))
            except Exception as exc:
                raise RunError(f"{type(exc).__name__}: {exc}") from exc

    @asynccontextmanager
    async def turn(self, run_id: str, target: EventSink) -> AsyncIterator[None]:
        """Mark ``run_id`` as the run in progress, with the history it starts from."""
        sink = self.sink
        self.since, saved = sink.cursor, sink.saved
        records = await session_records(self.store, self.lease.session_id)
        self.history = {**records, "events": records["events"][:saved]}
        sink.stream.trim(self.since)
        sink.run, self.running = target, run_id
        try:
            yield
        finally:
            sink.run, self.running = None, ""

    async def approve(self, run_id: str, plan: PullRequestPlan) -> None:
        """Ask on the session stream; ``PullRequestDenied`` unless the user allows this one pull request."""
        harness = self.agent.harness
        question = plan.question()
        answer = await self.sink.interaction.request_user_input(
            question=question,
            choices=SINGLE_USE_CHOICES,
            default=DENY,
            kind="approval",
            metadata={
                "tool_name": "pull_request",
                "tool_call_id": "",
                "target": plan.repo,
                "detail": question,
                "bytes": sum(len(text.encode()) for text in plan.files.values()),
                "server_run_id": run_id,
            },
            emit=harness.emit,
        )
        if answer.strip().lower() != ALLOW_ONCE.lower():
            raise PullRequestDenied("You declined this pull request; nothing left the sandbox")

    async def remember(self, **details: Any) -> None:
        await asyncio.to_thread(self.store.update_details, self.lease.session_id, **details)


class CodingAgentBackend:
    """``RunBackend`` and ``RunControl`` for the sessions Symphony Web holds."""

    def __init__(
        self,
        workspace: Path,
        model: str | None = None,
        *,
        manager: RunManager | None = None,
        open_workspaces: OpenWorkspaces | None = None,
        open_github: OpenGitHub | None = None,
    ) -> None:
        self.model = model
        self.manager = manager or RunManager()
        self.sessions: dict[str, LiveSession] = {}
        # The web client's sessions, read for history.
        self.store = JsonlPersistence(sessions_dir(client=CLIENT))
        self.store.client = CLIENT
        self.workspaces = open_workspaces(self.store) if open_workspaces else LocalWorkspaces(workspace, self.store)
        self.workspace = self.workspaces.path
        self.open_github = open_github
        self._opening = asyncio.Lock()
        self._closed = False

    async def open(
        self,
        session_id: str | None = None,
        model: str | None = None,
        *,
        repo: str | None = None,
        branch: str | None = None,
    ) -> LiveSession:
        """Hold ``session_id`` (a new session when None) with its own agent and workspace.

        A session this server already holds is returned as it is; the model a
        prompt names applies when that run starts. ``RuntimeError`` when
        another process holds the session, ``AgentStartError`` when its agent
        cannot start, ``WorkspaceError`` when its workspace cannot.
        """
        if session_id is not None and session_id in self.sessions:
            return self.sessions[session_id]
        if session_id is not None:
            return await self._hold(session_id, model, await self.workspaces.attach(session_id))
        sid = str(uuid.uuid4())
        workspace = await self.workspaces.create(sid, repo, branch)
        try:
            return await self._hold(sid, model, workspace)
        except BaseException:
            await self._discard(sid)
            raise

    async def _hold(self, sid: str, model: str | None, workspace: SessionWorkspace) -> LiveSession:
        async with self._opening:
            if self._closed:
                raise RuntimeError("Web server is shutting down")
            if sid in self.sessions:
                return self.sessions[sid]
            lease = claim_session(sid, workspace=workspace.path, kind=CLIENT, model_id=model or self.model or "")
            try:
                sink = SessionSink(sid)
                sink.saved = len(await self.store.load_events(session_id=sid))
                agent = await asyncio.to_thread(self._build, sid, model or self.model, sink, workspace)
            except BaseException:
                lease.release()
                raise
            live = LiveSession(lease, agent, sink, self.store, workspace)
            self.sessions[sid] = live
            return live

    async def _discard(self, sid: str) -> None:
        await self.workspaces.delete(sid)
        if await asyncio.to_thread(self.store.holds, sid):
            await self.store.delete_session(sid)

    def _build(
        self, session_id: str, model: str | None, sink: SessionSink, workspace: SessionWorkspace
    ) -> CodingAgent:
        try:
            agent = build_agent(
                workspace=workspace.path, model_id=model, session_id=session_id, sink=sink, client=CLIENT,
                executor=workspace.executor,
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

        return await self._start(live, submission.context, execute, prompt=True)

    async def _start(self, live: LiveSession, context: RunContext, execute: RunCoroutine, *, prompt: bool) -> RunRecord:
        record = await self.manager.start(context, execute)
        live.runs.add(record.run_id)
        watcher = asyncio.create_task(self._announce_end(live, record, prompt=prompt))
        live.watchers.add(watcher)
        watcher.add_done_callback(live.watchers.discard)
        return record

    async def _announce_end(self, live: LiveSession, record: RunRecord, *, prompt: bool) -> None:
        """Put the run's end on its session stream once its status is final, then record what it changed."""
        async with record.condition:
            await record.condition.wait_for(lambda: record.status in FINISHED)
        live.runs.discard(record.run_id)
        if prompt:
            await live.remember(status=record.status)
        await live.sink.end_run(record.run_id, record.status, record.error)
        if prompt and live.workspace.base and not self._closed:
            try:
                changed = await session_diff(live.workspace.executor, live.workspace.base)
            except (ChangesError, OSError) as exc:
                logger.warning("Session %s has no line counts: %s", live.lease.session_id, exc)
                return
            await live.remember(diff={"added": changed.added, "removed": changed.removed})

    async def summaries(self) -> list[dict[str, object]]:
        """Every saved session with its title, status, repository, model and line counts."""
        rows = await session_summaries(self.store)
        details = await asyncio.to_thread(self._saved_details, [str(row["session_id"]) for row in rows])
        return [{**row, **self._extras(row, *saved)} for row, saved in zip(rows, details, strict=True)]

    def _saved_details(self, session_ids: list[str]) -> list[tuple[dict[str, Any], str]]:
        return [(self.store.details(sid), self.store.checkpoint_status(sid)) for sid in session_ids]

    def _extras(self, row: dict[str, object], saved: dict[str, Any], checkpoint: str) -> dict[str, object]:
        live = self.sessions.get(str(row["session_id"]))
        if live is not None and live.sink.interaction.pending:
            status = "needs_approval"
        elif live is not None and live.running:
            status = "running"
        else:
            status = STATUSES.get(str(saved.get("status") or checkpoint), "")
        first_line = next(iter(str(row["first_message"]).strip().splitlines()), "")
        extras = {
            "title": first_line[:TITLE_CHARS],
            "status": status,
            **{name: saved.get(name) for name in ("repo", "branch", "model", "diff")},
        }
        return {"owned": live is not None, **{name: value for name, value in extras.items() if value}}

    async def title(self, session_id: str) -> str:
        rows = await self.summaries()
        return next((str(row["title"]) for row in rows if row["session_id"] == session_id and "title" in row),
                    "Changes from Symphony")

    async def require(self, session_id: str) -> None:
        if session_id not in self.sessions and not await asyncio.to_thread(self.store.holds, session_id):
            raise KeyError(session_id)

    async def diff(self, session_id: str) -> SessionDiff:
        live = self.sessions.get(session_id)
        workspace = live.workspace if live else await self.workspaces.attach(session_id)
        return await session_diff(workspace.executor, workspace.base)

    async def fork(self, session_id: str, checkpoint_id: int | None) -> tuple[str, int]:
        new_id, selected = await self.store.fork_session(session_id, checkpoint_id)
        try:
            await self.workspaces.fork(session_id, new_id)
        except BaseException:
            await self._discard(new_id)
            raise
        return new_id, selected

    async def pull_request(self, session_id: str, *, title: str, body: str, branch: str) -> dict[str, Any]:
        """Open or update the session's pull request, after the user approves it on the session stream."""
        live = self.sessions[session_id]
        if self.open_github is None:
            raise PullRequestError("This server has no GitHub connection for pull requests")
        if live.runs:
            raise SessionBusy("Wait for the session's run to finish, or stop it, then open the pull request")
        github = self.open_github(live.agent)
        outcome: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()

        async def execute(run_id: str, sink: EventSink) -> None:
            async with live.turn(run_id, sink):
                try:
                    outcome.set_result(await self._publish(live, run_id, github, title, body, branch))
                except PullRequestDenied as exc:
                    outcome.set_exception(exc)
                except Exception as exc:
                    outcome.set_exception(exc)
                    raise

        record = await self._start(live, run_context(session_id), execute, prompt=False)
        async with record.condition:
            await record.condition.wait_for(lambda: record.status in FINISHED)
        if not outcome.done():
            raise PullRequestDenied("The pull request was cancelled")
        return outcome.result()

    async def _publish(
        self, live: LiveSession, run_id: str, github: GitHub, title: str, body: str, branch: str
    ) -> dict[str, Any]:
        details = await asyncio.to_thread(self.store.details, live.lease.session_id)
        saved = details.get("pull_request") or {}
        plan = await plan_pull_request(
            live.workspace, saved, title=title, body=body,
            branch=branch or saved.get("branch") or f"symphony/{live.lease.session_id[:8]}",
        )
        if self._denied(live.agent):
            raise PullRequestDenied("An approvals.deny rule blocks GitHub writes")
        await live.approve(run_id, plan)
        return await publish_pull_request(github, plan, lambda state: live.remember(pull_request=state))

    def _denied(self, agent: CodingAgent) -> bool:
        server = agent.config.sandbox.github_server
        return any(
            matching_rule(
                agent.config.approvals.deny, "mcp", {"action": "call", "server": server, "tool": tool}, agent.workspace
            )
            for tool in GITHUB_TOOLS
        )

    async def delete(self, session_id: str) -> None:
        """Stop the session's runs, delete its workspace, then its saved history."""
        async with self._opening:
            live = self.sessions.pop(session_id, None)
            lease = live.lease if live else claim_session(session_id, workspace=self.workspace, kind=CLIENT)
            try:
                if live is not None:
                    await self._stop(live)
                await self._discard(session_id)
            finally:
                lease.release()

    async def _stop(self, live: LiveSession) -> None:
        for run_id in tuple(live.runs):
            await self.manager.cancel(run_id)
        await asyncio.gather(*tuple(live.watchers), return_exceptions=True)
        live.sink.stream.close()
        try:
            await live.agent.harness.shutdown_children()
            await live.agent.shutdown()
        except Exception:
            logger.exception("Session %s did not shut down cleanly", live.lease.session_id)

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
        for live in list(self.sessions.values()):
            try:
                await self._stop(live)
            finally:
                live.lease.release()
        self.sessions.clear()
        await self.workspaces.close()


def run_context(session_id: str, attachments: Sequence[str] = ()) -> RunContext:
    """The context of a run on a session this server holds, with its staged images."""
    return RunContext(session_id=session_id, metadata={ATTACHMENTS: tuple(attachments)} if attachments else {})


__all__ = [
    "AgentStartError",
    "CLIENT",
    "CodingAgentBackend",
    "LiveSession",
    "PullRequestDenied",
    "RunError",
    "SessionBusy",
    "mcp_github",
    "run_context",
]
