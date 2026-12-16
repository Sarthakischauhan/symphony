"""``symphony web``: core_server's run routes and Symphony Web's own, on one loopback port.

One uvicorn process serves the built frontend, core_server's router under
``/api`` (models, runs, run events, answers and interrupts), and the session
routes in :mod:`coding_agent.web.routes`. Each open session is an in-process
``CodingAgent`` (:mod:`coding_agent.web.backend`). :mod:`coding_agent.web.guard`
checks every request first.
"""

from __future__ import annotations

import argparse
import asyncio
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
from typing import Any, Optional
from types import FrameType

import httpx
import uvicorn
from core_ai import build_default_registry, default_model_id
from core_ai.models.discovery import refresh_models
from core_ai.providers.defaults import latest_model_id
from coding_agent.browser import open_url
from core_ai.registry import ModelRegistry
from core_server import RunContext, ServerConfig, create_router, install_middlewares
from fastapi import FastAPI, HTTPException, Request

from coding_agent.config.config import ensure_spawn_settings
from coding_agent.config.credentials import load_provider_env
from coding_agent.web.assets import AssetsError, resolve_static
from coding_agent.web.backend import CodingAgentBackend, run_context
from coding_agent.web.guard import WebGuard
from coding_agent.web.routes import create_web_router
from coding_agent.web.terminal import create_terminal_router

# uvicorn waits this long for open event streams before it stops the server.
# The same wait the old per-session worker processes got to exit.
SHUTDOWN_GRACE_SECONDS = 5


def create_app(
    workspace: Path,
    model: str | None,
    *,
    static: Optional[Path],
    origin: str,
    token: str,
    client: str = "web",
    options: Optional[dict[str, Any]] = None,
) -> FastAPI:
    """The Symphony Web app for ``workspace``, answering only on ``origin`` with ``token``.

    ``static`` is the built frontend, or None for the API alone. ``client`` names
    whose sessions it opens and lists (``web`` or ``tui``).
    """
    settings = ensure_spawn_settings(workspace)
    follow_latest = not model and not settings.model_pinned
    backend = CodingAgentBackend(workspace, None if follow_latest else model, client=client, options=options)
    async def wait_before_open() -> None:
        if follow_latest:
            await wait_for_catalog(registry.namespaces())

    backend.before_open = wait_before_open
    registry = build_default_registry()

    async def resolve_run_context(request: Request, session_id: str | None) -> RunContext:
        # Runs go only to sessions this server holds; opening one claims it first.
        del request
        if session_id is None or session_id not in backend.sessions:
            raise HTTPException(status_code=409, detail="Resume session first")
        return run_context(session_id)

    config = ServerConfig(
        registry=registry,
        model_id=default_model(
            registry, model or (settings.last_model if settings.model_pinned else ""), follow_latest=follow_latest,
        ),
        resolve_run_context=resolve_run_context,
    )
    # Composer images live here until the server stops; the agent reads them by path.
    uploads = Path(tempfile.mkdtemp(prefix="symphony-web-uploads-"))

    refresh_tasks: list[asyncio.Task[None]] = []
    scheduled_providers: set[str] = set()

    async def refresh_catalog(providers: tuple[str, ...]) -> None:
        try:
            await refresh_models(providers)
        except (ValueError, OSError, TimeoutError, httpx.HTTPError):
            return  # Keep serving the bundled catalog offline.
        if model or settings.model_pinned:
            return
        try:
            latest = latest_model_id(registry)
        except RuntimeError:
            return
        for live in backend.sessions.values():
            agent = live.agent
            if agent.harness.model_id == latest or agent.harness.messages:
                continue
            agent.harness.model_id = latest
            await agent.sink.deliver("chrome", {"model": latest, "context_limit": agent.harness.state.context_limit(latest)})

    def schedule_refresh(providers: tuple[str, ...]) -> None:
        missing = tuple(provider for provider in providers if provider not in scheduled_providers)
        if missing:
            scheduled_providers.update(missing)
            refresh_tasks.append(asyncio.create_task(refresh_catalog(missing)))

    async def wait_for_catalog(providers: tuple[str, ...]) -> None:
        # Onboarding can configure a provider after the server has started.
        schedule_refresh(providers)
        for task in refresh_tasks:
            await asyncio.shield(task)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        schedule_refresh(registry.namespaces())
        try:
            yield
        finally:
            for task in refresh_tasks:
                task.cancel()
            try:
                await asyncio.gather(*refresh_tasks, return_exceptions=True)
                await backend.shutdown()
            finally:
                shutil.rmtree(uploads, ignore_errors=True)

    app = FastAPI(title="Symphony Web", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.backend = backend
    app.state.uploads = uploads
    install_middlewares(app, config, prefix="/api")
    # Added last, so it runs first.
    app.add_middleware(WebGuard, origin=origin, token=token)
    app.include_router(create_router(config, run_backend=backend, prefix="/api"))
    # Before the web routes, whose last route serves any GET path as a page asset.
    app.include_router(create_terminal_router(backend, wait_for_catalog=wait_for_catalog))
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


def default_model(registry: ModelRegistry, preferred: str | None, *, follow_latest: bool = False) -> str:
    """The model a new session starts with, as ``build_agent`` picks it; empty with no provider."""
    try:
        return default_model_id(registry, preferred or None, follow_latest=follow_latest)
    except RuntimeError:
        return ""


class Server(uvicorn.Server):
    """uvicorn's server; closes session streams before the graceful wait."""

    def __init__(self, config: uvicorn.Config, backend: CodingAgentBackend) -> None:
        super().__init__(config)
        self.backend = backend

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self.backend.close_streams()
        await super().shutdown(sockets)


def stopped(signum: int, frame: FrameType | None) -> None:
    """The stop signal uvicorn re-raises once it has shut down: the server already stopped."""


def main(argv: Sequence[str] | None = None) -> int:
    """``symphony web``: serve the workspace on a free loopback port until Ctrl-C; the exit status."""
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
    # Listen now, so the browser's first request waits in the backlog until uvicorn starts.
    listener.listen()
    origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
    token = secrets.token_urlsafe(32)
    app = create_app(workspace, args.model, static=static, origin=origin, token=token)
    # No access log: the event stream URL carries the capability token.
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
    # Capability stays in the URL fragment, never in the HTTP request or logs.
    if not args.no_browser:
        browser_timer = threading.Timer(0.2, open_url, args=[f"{origin}/#{token}"])
        browser_timer.start()
    else:
        print(f"Open {origin}/#{token} in a trusted local browser", flush=True)
    # uvicorn shuts down gracefully on SIGINT/SIGTERM, then re-raises the signal to
    # the handler it found; Ctrl-C is how this server stops, so that handler is quiet.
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
