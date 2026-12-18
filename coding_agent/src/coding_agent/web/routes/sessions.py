from __future__ import annotations

import base64
import binascii
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Optional

from core_server.config import is_accepted_model
from fastapi import APIRouter, Header, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from coding_agent.protocols.requests import git_branch, session_records
from coding_agent.sandbox.changes import ChangesError
from coding_agent.sandbox.pull_requests import GitHubError, PullRequestError
from coding_agent.sandbox.workspaces import WorkspaceChoiceError, WorkspaceError
from coding_agent.web.backend import AgentStartError, CodingAgentBackend, LiveSession, SessionBusy, run_context
from coding_agent.web.guard import MAX_ATTACHMENTS, MAX_IMAGE_BYTES
from coding_agent.web.stream import StreamGone, parse_cursor, with_heartbeat
from core_server import (
    RunAccepted,
    RunCapacityError,
    RunRequest,
    RunSubmission,
    ServerConfig,
    ThinkingLevel,
    encode_sse,
)

IMAGE_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}


class OpenSession(BaseModel):

    model_config = ConfigDict(extra="forbid")

    model: Optional[str] = Field(default=None, min_length=1, max_length=200)


class CreateSession(OpenSession):

    repo: Optional[str] = Field(default=None, min_length=3, max_length=200)
    branch: Optional[str] = Field(default=None, min_length=1, max_length=200)


class OpenPullRequest(BaseModel):

    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="", max_length=250)
    body: str = Field(default="", max_length=60_000)
    branch: str = Field(default="", max_length=200)


class OpenedPullRequest(BaseModel):

    url: str
    number: int
    branch: str


class OpenedSession(BaseModel):

    session_id: str
    model: str


class ForkSession(BaseModel):

    model_config = ConfigDict(extra="forbid")

    checkpoint_id: Optional[StrictInt] = Field(default=None, ge=1)


class Attachment(BaseModel):

    model_config = ConfigDict(extra="forbid")

    filename: str = ""
    media_type: str
    data_url: str


class ImageRun(BaseModel):

    model_config = ConfigDict(extra="forbid")

    message: str = Field(..., min_length=1)
    model_id: Optional[str] = Field(default=None, min_length=1)
    reasoning_effort: Optional[ThinkingLevel] = None
    attachments: list[Attachment] = Field(..., min_length=1, max_length=MAX_ATTACHMENTS)


def stage_attachments(attachments: list[Attachment], folder: Path) -> list[str]:
    decoded: list[tuple[str, bytes]] = []
    for item in attachments:
        if item.media_type not in IMAGE_TYPES:
            raise ValueError("Attachments must be PNG, JPEG, GIF or WebP images")
        prefix = f"data:{item.media_type};base64,"
        if not item.data_url.startswith(prefix):
            raise ValueError("Attachment data must be a base64 data URL of its media type")
        try:
            data = base64.b64decode(item.data_url[len(prefix) :], validate=True)
        except binascii.Error as exc:
            raise ValueError("Attachment data is not valid base64") from exc
        if not 0 < len(data) < MAX_IMAGE_BYTES:
            raise ValueError("Each image must be under 20 MiB")
        decoded.append((IMAGE_TYPES[item.media_type], data))
    paths: list[str] = []
    for suffix, data in decoded:
        path = folder / f"{uuid.uuid4().hex}{suffix}"
        path.write_bytes(data)
        paths.append(str(path))
    return paths


def create_sessions_router(
    backend: CodingAgentBackend,
    config: ServerConfig,
    *,
    uploads: Path,
) -> APIRouter:
    router = APIRouter()

    def check_model(model: str | None) -> None:
        if model and not is_accepted_model(config, model):
            raise HTTPException(status_code=422, detail="Unsupported model")

    async def known(session_id: uuid.UUID) -> str:
        try:
            await backend.require(str(session_id))
        except KeyError:
            raise HTTPException(status_code=404, detail="Unknown session") from None
        return str(session_id)

    async def open_session(
        session_id: str | None, model: str | None, *, repo: str | None = None, branch: str | None = None
    ) -> LiveSession:
        check_model(model)
        try:
            return await backend.open(session_id, model, repo=repo, branch=branch)
        except WorkspaceChoiceError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (AgentStartError, WorkspaceError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/api/info")
    def info() -> dict[str, object]:
        path, repos = backend.workspace, backend.workspaces.repos
        home = Path.home()
        display = f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)
        offered = {
            "diff": True,
            "delete": True,
            "pull_request": backend.open_github is not None,
            "repos": backend.workspaces.isolated,
        }
        return {
            "path": str(path),
            "display": display,
            "name": path.name,
            "branch": "" if backend.workspaces.isolated else git_branch(path),
            "capabilities": [name for name, available in offered.items() if available],
            **({"allowed_repos": list(repos)} if backend.workspaces.isolated else {}),
        }

    @router.get("/api/sessions")
    async def sessions() -> list[dict[str, object]]:
        return await backend.summaries()

    @router.post("/api/sessions", response_model=OpenedSession)
    async def create_session(body: CreateSession) -> OpenedSession:
        live = await open_session(None, body.model, repo=body.repo, branch=body.branch)
        return OpenedSession(session_id=live.lease.session_id, model=live.agent.harness.model_id)

    @router.post("/api/sessions/{session_id}/resume", response_model=OpenedSession)
    async def resume_session(session_id: uuid.UUID, body: OpenSession) -> OpenedSession:
        sid = await known(session_id)
        live = await open_session(sid, body.model)
        return OpenedSession(session_id=sid, model=live.agent.harness.model_id)

    @router.delete("/api/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_session(session_id: uuid.UUID) -> None:
        sid = await known(session_id)
        try:
            await backend.delete(sid)
        except WorkspaceError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/api/sessions/{session_id}/diff")
    async def diff(session_id: uuid.UUID) -> dict[str, object]:
        sid = await known(session_id)
        try:
            return (await backend.diff(sid)).to_json()
        except ChangesError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (WorkspaceError, OSError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @router.post("/api/sessions/{session_id}/pull_request", response_model=OpenedPullRequest)
    async def pull_request(session_id: uuid.UUID, body: OpenPullRequest) -> OpenedPullRequest:
        sid = await known(session_id)
        if sid not in backend.sessions:
            raise HTTPException(status_code=409, detail="Resume session first")
        title = body.title.strip() or await backend.title(sid)
        try:
            opened = await backend.pull_request(sid, title=title, body=body.body, branch=body.branch.strip())
        except GitHubError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except (PullRequestError, ChangesError, SessionBusy) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return OpenedPullRequest(**opened)

    @router.get("/api/sessions/{session_id}")
    async def session(session_id: uuid.UUID) -> dict[str, object]:
        sid = str(session_id)
        live = backend.sessions.get(sid)
        if live is None:
            return {**await session_records(backend.store, sid), "owned": False, "model": "", "cursor": 0, "running": ""}
        return {**await live.view(), "owned": True, "model": live.agent.harness.model_id}

    @router.get("/api/sessions/{session_id}/events")
    async def session_events(
        session_id: uuid.UUID,
        after: str | None = Query(default=None),
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    ) -> StreamingResponse:
        sid = str(session_id)
        live = backend.sessions.get(sid)
        if live is None:
            raise HTTPException(status_code=409, detail="Resume session first")
        try:
            numbers = []
            if after:
                numbers.append(parse_cursor(after, live.sink.stream))
            if last_event_id:
                numbers.append(parse_cursor(last_event_id, live.sink.stream))
            if not numbers:
                raise StreamGone(after)
            events = live.sink.stream.read(max(numbers))
        except StreamGone:
            raise HTTPException(status_code=410, detail="Session stream moved on; reopen the session") from None

        async def stream() -> AsyncIterator[str]:
            async for number, event in events:
                yield encode_sse(event, event_id=live.sink.stream.event_id(number))

        return StreamingResponse(
            with_heartbeat(stream()),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get("/api/sessions/{session_id}/checkpoints")
    async def session_checkpoints(session_id: uuid.UUID) -> dict[str, object]:
        try:
            checkpoints = await backend.store.list_fork_checkpoints(str(session_id))
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"checkpoints": checkpoints}

    @router.post("/api/sessions/{session_id}/fork")
    async def fork_session(session_id: uuid.UUID, body: ForkSession) -> dict[str, object]:
        sid = str(session_id)
        try:
            new_id, selected = await backend.fork(sid, body.checkpoint_id)
        except WorkspaceError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            missing = str(exc) == "session not found"
            raise HTTPException(status_code=404 if missing else 400, detail=str(exc)) from exc
        return {
            "event": "session_created",
            "payload": {"session_id": new_id, "source_session_id": sid, "checkpoint_id": selected},
        }

    @router.post(
        "/api/sessions/{session_id}/runs",
        response_model=RunAccepted,
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def start_image_run(session_id: uuid.UUID, body: ImageRun, request: Request) -> RunAccepted:
        sid = str(session_id)
        if sid not in backend.sessions:
            raise HTTPException(status_code=409, detail="Resume session first")
        if len(body.message) > config.max_message_chars:
            raise HTTPException(status_code=413, detail="Message is too large")
        check_model(body.model_id)
        try:
            paths = stage_attachments(body.attachments, uploads)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        run = RunRequest(
            message=body.message, session_id=sid, model_id=body.model_id, reasoning_effort=body.reasoning_effort
        )
        try:
            record = await backend.submit(RunSubmission(context=run_context(sid, paths), request=run))
        except RunCapacityError:
            for path in paths:
                Path(path).unlink(missing_ok=True)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Run capacity is full",
                headers={"Retry-After": "1"},
            ) from None
        return RunAccepted(
            run_id=record.run_id,
            session_id=sid,
            status=record.status,
            events_url=request.url_for("stream_run_events", run_id=record.run_id).path,
        )

    return router
