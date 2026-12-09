"""Symphony Web's own routes, beside core_server's run routes under ``/api``.

core_server serves ``/api/models``, ``/api/runs`` (start a text prompt), and
each run's status, events, answer, interrupt and cancel. These routes add what
a coding session needs on top: the session list and history, opening a
session, the session's event stream (every event its agent emits, between runs
too), forking a session at a completed turn, workspace info, artifacts, and
starting a run with images (a run request has no attachment field, and images
need a larger body limit).
"""

from __future__ import annotations

import base64
import binascii
import mimetypes
import secrets
import uuid
from pathlib import Path
from typing import Optional

from collections.abc import AsyncIterator

from core_server import RunAccepted, RunCapacityError, RunRequest, RunSubmission, ServerConfig, ThinkingLevel
from core_server.config import is_accepted_model
from core_server import encode_sse
from fastapi import APIRouter, Header, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from coding_agent.addons.artifacts.store import ArtifactStore
from coding_agent.config.config import ensure_spawn_settings
from coding_agent.protocols.requests import git_branch, session_records, session_summaries
from coding_agent.web.backend import AgentStartError, CodingAgentBackend, LiveSession, run_context
from coding_agent.web.stream import StreamGone, parse_cursor
from coding_agent.web.guard import ARTIFACT_ROUTE, MAX_ATTACHMENTS, MAX_IMAGE_BYTES
from coding_agent.welcome_art import installed_version, load_art

IMAGE_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}
# Artifact files run in an opaque origin with scripts but nothing of the app:
# no cookies, storage, forms, popups or requests back to it, and only the app
# may frame them.
ARTIFACT_CSP = (
    "sandbox allow-scripts; default-src 'self' https: data: blob: 'unsafe-inline' 'unsafe-eval'; "
    "connect-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors {origin}"
)
STATIC_TYPES = {
    ".html": "text/html",
    ".js": "text/javascript",
    ".css": "text/css",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
}


class OpenSession(BaseModel):
    """Open a session; ``model`` is the model a new session starts with."""

    model_config = ConfigDict(extra="forbid")

    model: Optional[str] = Field(default=None, min_length=1, max_length=200)


class OpenedSession(BaseModel):
    """The session a create or resume opened, and the model its agent runs."""

    session_id: str
    model: str


class ForkSession(BaseModel):
    """Fork at ``checkpoint_id`` (a completed turn, from 1); the latest one when omitted."""

    model_config = ConfigDict(extra="forbid")

    checkpoint_id: Optional[StrictInt] = Field(default=None, ge=1)


class Attachment(BaseModel):
    """One composer image, as a base64 data URL."""

    model_config = ConfigDict(extra="forbid")

    filename: str = ""
    media_type: str
    data_url: str


class ImageRun(BaseModel):
    """A ``POST /api/runs`` body for the session in the path, plus its images."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(..., min_length=1)
    model_id: Optional[str] = Field(default=None, min_length=1)
    reasoning_effort: Optional[ThinkingLevel] = None
    attachments: list[Attachment] = Field(..., min_length=1, max_length=MAX_ATTACHMENTS)


def stage_attachments(attachments: list[Attachment], folder: Path) -> list[str]:
    """Write composer images to files; the agent reads them by path."""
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


def create_web_router(
    backend: CodingAgentBackend,
    config: ServerConfig,
    *,
    static: Optional[Path],
    uploads: Path,
    origin: str,
    artifact_token: str,
) -> APIRouter:
    """Routes for the sessions ``backend`` holds; mount after core_server's router."""
    router = APIRouter()
    artifacts = ArtifactStore(backend.store.root)

    def check_model(model: str | None) -> None:
        if model and not is_accepted_model(config, model):
            raise HTTPException(status_code=422, detail="Unsupported model")

    async def open_session(session_id: str | None, model: str | None) -> LiveSession:
        check_model(model)
        try:
            return await backend.open(session_id, model)
        except AgentStartError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/api/info")
    def info(dirty: bool = False) -> dict[str, object]:
        """The workspace and its git branch; ``dirty=true`` also runs ``git status`` for uncommitted changes."""
        from coding_agent.tui.chrome import read_git_dirty

        path = backend.workspace
        home = Path.home()
        display = f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)
        branch = git_branch(path)
        reply: dict[str, object] = {"path": str(path), "display": display, "name": path.name, "branch": branch}
        if dirty:
            reply["dirty"] = bool(branch) and read_git_dirty(path)
        return reply

    @router.get("/api/sessions")
    async def sessions() -> list[dict[str, object]]:
        return [
            {**item, "owned": item["session_id"] in backend.sessions}
            for item in await session_summaries(backend.store)
        ]

    @router.post("/api/sessions", response_model=OpenedSession)
    async def create_session(body: OpenSession) -> OpenedSession:
        live = await open_session(None, body.model)
        return OpenedSession(session_id=live.lease.session_id, model=live.agent.harness.model_id)

    @router.post("/api/sessions/{session_id}/resume", response_model=OpenedSession)
    async def resume_session(session_id: uuid.UUID, body: OpenSession) -> OpenedSession:
        sid = str(session_id)
        known = {str(item["session_id"]) for item in await session_summaries(backend.store)}
        if sid not in known and sid not in backend.sessions:
            raise HTTPException(status_code=404, detail="Unknown session")
        live = await open_session(sid, body.model)
        return OpenedSession(session_id=sid, model=live.agent.harness.model_id)

    @router.get("/api/sessions/{session_id}")
    async def session(session_id: uuid.UUID) -> dict[str, object]:
        """The saved history; for a held session also the stream cursor to follow and the run in progress."""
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
        """A held session's events after ``after`` (or ``Last-Event-ID``), as SSE ``<session>:<hold>:<n>`` ids.

        410 when the cursor is bare or missing, the hold does not match, or
        the stream no longer holds that position: reopen the session.
        """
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
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get("/api/sessions/{session_id}/welcome")
    def session_welcome(session_id: uuid.UUID) -> dict[str, object]:
        """What a held session loaded, for a client's start screen: the facts the TUI's welcome card shows."""
        live = backend.sessions.get(str(session_id))
        if live is None:
            raise HTTPException(status_code=409, detail="Resume session first")
        agent = live.agent
        harness = agent.harness
        return {
            "version": installed_version(),
            "agents_md": (backend.workspace / "AGENTS.md").is_file(),
            "skills": len(agent.skills.registry.skills),
            "plugins": sum(1 for plugin in agent.plugins.plugins if plugin.enabled),
            "personality": ensure_spawn_settings(backend.workspace).personality or "",
            "art": load_art(backend.workspace),
            "model": harness.model_id,
            "context_limit": harness.state.context_limit(harness.model_id),
        }

    @router.get("/api/sessions/{session_id}/checkpoints")
    async def session_checkpoints(session_id: uuid.UUID) -> dict[str, object]:
        """The completed turns a fork can start from, as the stdio ``session/checkpoints`` reply."""
        try:
            checkpoints = await backend.store.list_fork_checkpoints(str(session_id))
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"checkpoints": checkpoints}

    @router.post("/api/sessions/{session_id}/fork")
    async def fork_session(session_id: uuid.UUID, body: ForkSession) -> dict[str, object]:
        """Copy the session through a completed turn into a new one; the stdio ``session_created`` event."""
        sid = str(session_id)
        try:
            new_id, selected = await backend.store.fork_session(sid, body.checkpoint_id)
        except ValueError as exc:
            missing = str(exc) == "session not found"
            raise HTTPException(status_code=404 if missing else 400, detail=str(exc)) from exc
        return {
            "event": "session_created",
            "payload": {"session_id": new_id, "source_session_id": sid, "checkpoint_id": selected},
        }

    @router.get("/api/sessions/{session_id}/artifacts")
    def session_artifacts(session_id: uuid.UUID) -> dict[str, object]:
        sid = str(session_id)
        return {
            "artifacts": [manifest.to_json() for manifest in artifacts.manifests(sid)],
            "base": f"/{ARTIFACT_ROUTE}/{artifact_token}/{sid}",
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
            # As core_server answers a full POST /api/runs.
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

    @router.get(f"/{ARTIFACT_ROUTE}/{{capability}}/{{session_id}}/{{artifact_id}}/{{relative:path}}")
    def artifact_file(capability: str, session_id: uuid.UUID, artifact_id: str, relative: str) -> Response:
        """``/artifacts/<artifact token>/<session>/<artifact>/v<N>/<file>``, sandboxed."""
        if not secrets.compare_digest(capability, artifact_token):
            raise HTTPException(status_code=403, detail="Invalid capability")
        try:
            # Rejects traversal, symlinks and folders.
            path = artifacts.file(str(session_id), artifact_id, relative)
        except (KeyError, ValueError):
            raise HTTPException(status_code=404, detail="Not found") from None
        return FileResponse(
            path,
            media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            headers={"Content-Security-Policy": ARTIFACT_CSP.format(origin=origin)},
        )

    @router.get("/{asset:path}")
    def frontend(asset: str) -> Response:
        if asset.startswith("api/") or asset == "api":
            return JSONResponse({"detail": "Not found"}, status_code=404)
        if static is None:
            # A headless server (`symphony serve`, or the one `symphony` starts) has no page.
            return JSONResponse({"detail": "Not found"}, status_code=404)
        root = static.resolve()
        path = (root / (asset or "index.html")).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            return JSONResponse({"detail": "Not found"}, status_code=404)
        return FileResponse(path, media_type=STATIC_TYPES.get(path.suffix, "application/octet-stream"))

    return router


__all__ = ["create_web_router", "stage_attachments"]
