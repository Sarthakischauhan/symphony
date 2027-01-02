"""``symphony web``: core_server's run routes and Symphony Web's own, on one loopback port.

One uvicorn process serves the built frontend, core_server's router under
``/api`` (models, runs, run events, answers and interrupts), and the session
routes in :mod:`coding_agent.web.routes`. Each open session is an in-process
``CodingAgent`` (:mod:`coding_agent.web.backend`). :mod:`coding_agent.web.guard`
checks every request first.
"""

from __future__ import annotations

import argparse
import secrets
import shutil
import signal
import socket
import sys
import tempfile
import threading
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from types import FrameType

import uvicorn
from core_ai.registry import ModelRegistry
from fastapi import FastAPI, HTTPException, Request

from coding_agent.config.config import ensure_spawn_settings
from coding_agent.config.credentials import load_provider_env
from coding_agent.system.open_url import open_url
from coding_agent.web.assets import AssetsError, resolve_static
from coding_agent.web.backend import CodingAgentBackend, run_context
from coding_agent.web.guard import WebGuard
from coding_agent.web.routes import create_web_router
from core_ai import build_default_registry, default_model_id
from core_server import RunContext, ServerConfig, create_router, install_middlewares

SHUTDOWN_GRACE_SECONDS = 5


def create_app(
    workspace: Path,
    model: str | None,
    *,
    static: Path,
    origin: str,
    token: str,
) -> FastAPI:
    backend = CodingAgentBackend(workspace, model)
    registry = build_default_registry()

    async def resolve_run_context(request: Request, session_id: str | None) -> RunContext:
        del request
        if session_id is None or session_id not in backend.sessions:
            raise HTTPException(status_code=409, detail="Resume session first")
        return run_context(session_id)

    config = ServerConfig(
        registry=registry,
        model_id=default_model(registry, model or ensure_spawn_settings(workspace).last_model),
        resolve_run_context=resolve_run_context,
    )
    uploads = Path(tempfile.mkdtemp(prefix="symphony-web-uploads-"))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            try:
                await backend.shutdown()
            finally:
                shutil.rmtree(uploads, ignore_errors=True)

    app = FastAPI(title="Symphony Web", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.backend = backend
    app.state.uploads = uploads
    install_middlewares(app, config, prefix="/api")
    app.add_middleware(WebGuard, origin=origin, token=token)
    app.include_router(create_router(config, run_backend=backend, prefix="/api"))
    app.include_router(
        create_web_router(
            backend,
            config,
            static=static,
            uploads=uploads,
            origin=origin,
            artifact_token=secrets.token_urlsafe(32),
        )
    )
    return app


def default_model(registry: ModelRegistry, preferred: str | None) -> str:
    try:
        return default_model_id(registry, preferred or None)
    except RuntimeError:
        return ""


class Server(uvicorn.Server):

    def __init__(self, config: uvicorn.Config, backend: CodingAgentBackend) -> None:
        super().__init__(config)
        self.backend = backend

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self.backend.close_streams()
        await super().shutdown(sockets)


def stopped(signum: int, frame: FrameType | None) -> None:
    pass


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="symphony web", description="Run Symphony in your local browser")
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--model")
    parser.add_argument("--port", type=int, default=0, help="Local port (default: choose a free port)")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    try:
        static = resolve_static()
    except AssetsError as exc:
        print(f"symphony web: error: {exc}", file=sys.stderr, flush=True)
        return 1
    workspace = Path(args.workspace).expanduser().resolve()
    load_provider_env(workspace)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", args.port))
    listener.listen()
    origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
    token = secrets.token_urlsafe(32)
    app = create_app(workspace, args.model, static=static, origin=origin, token=token)
    server = Server(
        uvicorn.Config(
            app,
            log_level="warning",
            access_log=False,
            timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS,
        ),
        backend=app.state.backend,
    )
    print(f"Symphony Web listening on {origin}", flush=True)
    browser_timer = None
    if not args.no_browser:
        browser_timer = threading.Timer(0.2, open_url, args=[f"{origin}/#{token}"])
        browser_timer.start()
    else:
        print(f"Open {origin}/#{token} in a trusted local browser", flush=True)
    previous = {signum: signal.signal(signum, stopped) for signum in (signal.SIGINT, signal.SIGTERM)}
    try:
        server.run(sockets=[listener])
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
        if browser_timer is not None:
            browser_timer.cancel()
        listener.close()
    print("Goodbye!", flush=True)
    return 0


__all__ = ["SHUTDOWN_GRACE_SECONDS", "Server", "create_app", "default_model", "main"]
