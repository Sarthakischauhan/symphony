"""HTTP API: start runs, read their status, stream events over SSE, and answer or interrupt them."""

import json
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version
from typing import Annotated, Any, AsyncIterator, Optional

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse

from core_harness import ControlPlaneEvent

from core_server.config import (AnswerRequest, ModelRegistryResponse, RunAccepted, RunInterrupted, RunRequest,
                                RunStatusResponse, RunSubmission, ServerConfig, is_accepted_model,
                                model_registry_response)
from core_server.runs import (InProcessRunBackend, RunBackend, RunCapacityError, RunControl, RunExecutor, RunManager,
                              RunNotFoundError, RunState, parse_last_event_id)

try:
    PACKAGE_VERSION = version("symphony-server")
except PackageNotFoundError:  # a source tree that was never installed
    PACKAGE_VERSION = "unknown"

_SSE_HEADERS = {"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"}


def encode_sse(event: ControlPlaneEvent, *, event_id: Optional[str] = None) -> str:
    """One SSE frame. The id defaults to ``<run_id>:<seq>`` from the payload."""
    run_id, seq = event.payload.get("run_id"), event.payload.get("seq")
    event_id = event_id or (f"{run_id}:{seq}" if run_id is not None and seq is not None else None)
    id_line = f"id: {event_id}\n" if event_id else ""
    return f"{id_line}event: {event.event_type}\ndata: {json.dumps(event.model_dump(), ensure_ascii=False)}\n\n"


def _validate_request(run: RunRequest, config: ServerConfig) -> None:
    history = run.conversation or []
    if len(run.message) > config.max_message_chars:
        raise HTTPException(status_code=413, detail="Message is too large")
    if len(history) > config.max_history_messages:
        raise HTTPException(status_code=413, detail="Conversation has too many messages")
    if sum(len(message.model_dump_json()) for message in history) > config.max_history_chars:
        raise HTTPException(status_code=413, detail="Conversation history is too large")
    if run.model_id and not is_accepted_model(config, run.model_id):
        raise HTTPException(status_code=422, detail="Unsupported model_id")


def create_router(config: ServerConfig, *, run_backend: RunBackend, prefix: str = "") -> APIRouter:
    """Routes for an application-owned FastAPI app, which must call ``run_backend.shutdown()`` on exit."""
    router = APIRouter(prefix=prefix)

    async def authorized(run_id: str, request: Request) -> RunState:
        """The run behind ``{run_id}``; 404 when it is missing or the caller may not see it."""
        try:
            record = await run_backend.get(run_id)
        except RunNotFoundError:
            raise HTTPException(status_code=404, detail="Run not found") from None
        if not await config.authorize_run(request, record.context):
            raise HTTPException(status_code=404, detail="Run not found")
        return record

    AuthorizedRun = Annotated[RunState, Depends(authorized)]

    @router.get("/health")
    def health() -> dict[str, object]:
        return {"ok": True, "version": PACKAGE_VERSION}

    # A model without a known context window omits ``contextWindow``.
    @router.get("/models", response_model=ModelRegistryResponse, response_model_exclude_none=True)
    def models() -> ModelRegistryResponse:
        return model_registry_response(config)

    @router.post("/runs", response_model=RunAccepted, status_code=status.HTTP_202_ACCEPTED)
    async def start_run(run: RunRequest, request: Request) -> RunAccepted:
        _validate_request(run, config)
        context = await config.resolve_run_context(request, run.session_id)
        if not context.session_id.strip():
            raise HTTPException(status_code=500, detail="Run context has an empty session_id")
        try:
            record = await run_backend.submit(RunSubmission(context=context, request=run))
        except RunCapacityError:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Run capacity is full",
                                headers={"Retry-After": "1"}) from None
        return RunAccepted(run_id=record.run_id, session_id=context.session_id, status=record.status,
                           events_url=request.url_for("stream_run_events", run_id=record.run_id).path)

    @router.get("/runs/{run_id}", response_model=RunStatusResponse)
    async def get_run(run_id: str, request: Request) -> RunStatusResponse:
        return (await authorized(run_id, request)).response()

    @router.get("/runs/{run_id}/events")
    async def stream_run_events(run_id: str, request: Request, after: int = Query(default=0, ge=0),
                                last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
                                ) -> StreamingResponse:
        await authorized(run_id, request)
        cursor = max(after, parse_last_event_id(last_event_id, run_id))

        async def frames() -> AsyncIterator[str]:
            async for ordinal, event in run_backend.events(run_id, after=cursor):
                yield encode_sse(event, event_id=f"{run_id}:{ordinal}")

        return StreamingResponse(frames(), media_type="text/event-stream", headers=_SSE_HEADERS)

    @router.post("/runs/{run_id}/cancel", response_model=RunStatusResponse)
    async def cancel_run(run_id: str, request: Request) -> RunStatusResponse:
        await authorized(run_id, request)
        return (await run_backend.cancel(run_id)).response()

    if isinstance(run_backend, RunControl):
        control = run_backend
        conflict = {"description": "No open question has that request_id: it is stale or already answered"}

        @router.post("/runs/{run_id}/answer", status_code=status.HTTP_204_NO_CONTENT, response_class=Response,
                     responses={status.HTTP_409_CONFLICT: conflict})
        async def answer_run(run_id: str, answer: AnswerRequest, authorized: AuthorizedRun) -> Response:
            if not await control.answer(run_id, answer.request_id, answer.value):
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="No open question with that request_id")
            return Response(status_code=status.HTTP_204_NO_CONTENT)

        @router.post("/runs/{run_id}/interrupt", response_model=RunInterrupted)
        async def interrupt_run(run_id: str, authorized: AuthorizedRun) -> RunInterrupted:
            return RunInterrupted(interrupted=await control.interrupt(run_id))

    return router


class RequestSizeLimitMiddleware:
    """Reject an oversized ``POST`` body to ``path`` with 413, by header or while it streams in."""

    class _TooLarge(Exception):
        pass

    def __init__(self, app: Any, *, max_bytes: int, path: str = "/runs") -> None:
        self.app, self.max_bytes, self.path = app, max_bytes, path

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if (scope.get("type"), scope.get("method"), scope.get("path")) != ("http", "POST", self.path):
            return await self.app(scope, receive, send)
        for name, value in scope.get("headers", []):
            if name.lower() == b"content-length" and value.isdigit() and int(value) > self.max_bytes:
                return await self._reject(send)
        received, started = 0, False

        async def limited_receive() -> dict[str, Any]:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise self._TooLarge
            return message

        async def tracked_send(message: dict[str, Any]) -> None:
            nonlocal started
            started = started or message.get("type") == "http.response.start"
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except self._TooLarge:
            if started:
                raise
            await self._reject(send)

    @staticmethod
    async def _reject(send: Any) -> None:
        body = json.dumps({"detail": "Request body is too large"}).encode()
        await send({"type": "http.response.start", "status": 413, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def install_middlewares(app: FastAPI, config: ServerConfig, *, prefix: str = "") -> None:
    """Request-size limit on ``POST {prefix}/runs`` and CORS for ``config.cors_origins``."""
    app.add_middleware(RequestSizeLimitMiddleware, max_bytes=config.max_request_bytes,
                       path=f"{prefix.rstrip('/')}/runs")
    app.add_middleware(CORSMiddleware, allow_origins=config.cors_origins, allow_methods=["*"], allow_headers=["*"])


def create_app(config: ServerConfig, *, run_backend: RunBackend | None = None,
               run_manager: RunManager | None = None) -> FastAPI:
    """A standalone app; embedding applications should use ``create_router``."""
    if run_backend is not None and run_manager is not None:
        raise ValueError("pass run_backend or run_manager, not both")
    backend = run_backend if run_backend is not None else InProcessRunBackend(RunExecutor(config), manager=run_manager)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await backend.shutdown()

    app = FastAPI(title="core-server", version=PACKAGE_VERSION, lifespan=lifespan)
    app.state.run_backend = backend
    install_middlewares(app, config)
    app.include_router(create_router(config, run_backend=backend))
    return app
