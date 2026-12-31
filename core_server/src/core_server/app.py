from __future__ import annotations

from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version
from typing import AsyncIterator

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import Response, StreamingResponse

from core_server.catalog import is_accepted_model, model_registry_response
from core_server.config import ServerConfig
from core_server.middleware import install_middlewares
from core_server.models import (
    AnswerRequest,
    ModelRegistryResponse,
    RunAccepted,
    RunInterrupted,
    RunRequest,
    RunStatusResponse,
    RunSubmission,
    SignalReceived,
)
from core_server.runs.backend import InProcessRunBackend, RunExecutor
from core_server.runs.manager import RunManager
from core_server.runs.protocols import (
    DurableControl,
    RunBackend,
    RunCapacityError,
    RunControl,
    RunNotFoundError,
    RunState,
)
from core_server.sse import encode_sse, parse_last_event_id

try:
    PACKAGE_VERSION = version("symphony-server")
except PackageNotFoundError:
    PACKAGE_VERSION = "unknown"

_SSE_HEADERS = {"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"}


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
    router = APIRouter(prefix=prefix)

    async def authorized(run_id: str, request: Request) -> RunState:
        try:
            record = await run_backend.get(run_id)
        except RunNotFoundError:
            raise HTTPException(status_code=404, detail="Run not found") from None
        if not await config.authorize_run(request, record.context):
            raise HTTPException(status_code=404, detail="Run not found")
        return record

    @router.get("/health")
    def health() -> dict[str, object]:
        return {"ok": True, "version": PACKAGE_VERSION}

    @router.get("/models", response_model=ModelRegistryResponse, response_model_exclude_none=True)
    def models() -> ModelRegistryResponse:
        return model_registry_response(config)

    @router.post("/runs", response_model=RunAccepted, status_code=status.HTTP_202_ACCEPTED)
    async def start_run(run: RunRequest, request: Request) -> RunAccepted:
        _validate_request(run, config)
        if run.start_at is not None and not isinstance(run_backend, DurableControl):
            raise HTTPException(status_code=422, detail="This server does not store runs, so it cannot start one later")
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
        async def answer_run(run_id: str, answer: AnswerRequest, _: RunState = Depends(authorized)) -> Response:
            if not await control.answer(run_id, answer.request_id, answer.value):
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="No open question with that request_id")
            return Response(status_code=status.HTTP_204_NO_CONTENT)

        @router.post("/runs/{run_id}/interrupt", response_model=RunInterrupted)
        async def interrupt_run(run_id: str, _: RunState = Depends(authorized)) -> RunInterrupted:
            return RunInterrupted(interrupted=await control.interrupt(run_id))

    if isinstance(run_backend, DurableControl):
        durable = run_backend

        @router.post("/signals/{token}", response_model=SignalReceived)
        async def receive_signal(token: str, request: Request) -> SignalReceived:
            payload = (await request.body()).decode("utf-8", errors="replace")
            if len(payload) > config.max_message_chars:
                raise HTTPException(status_code=413, detail="Signal is too large")
            try:
                return SignalReceived(accepted=await durable.signal(token, payload))
            except RunNotFoundError:
                raise HTTPException(status_code=404, detail="Signal not found") from None

    return router


def create_app(config: ServerConfig, *, run_backend: RunBackend | None = None,
               run_manager: RunManager | None = None) -> FastAPI:
    if run_backend is not None and run_manager is not None:
        raise ValueError("pass run_backend or run_manager, not both")
    backend = run_backend if run_backend is not None else InProcessRunBackend(RunExecutor(config), manager=run_manager)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if isinstance(backend, DurableControl):
            await backend.start()
        yield
        await backend.shutdown()

    app = FastAPI(title="core-server", version=PACKAGE_VERSION, lifespan=lifespan)
    app.state.run_backend = backend
    install_middlewares(app, config)
    app.include_router(create_router(config, run_backend=backend))
    return app
