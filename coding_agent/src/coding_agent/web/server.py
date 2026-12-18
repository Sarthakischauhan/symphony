"""``symphony web``: core_server's run routes and Symphony Web's own, on one port.

One uvicorn process serves the built frontend, core_server's router under
``/api`` (models, runs, run events, answers and interrupts), and the session
routes in :mod:`coding_agent.web.routes`. Each open session is an in-process
``CodingAgent`` (:mod:`coding_agent.web.backend`). :mod:`coding_agent.web.guard`
checks every request first.
"""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import signal
import socket
import sys
import tempfile
import threading
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from importlib.util import find_spec
from pathlib import Path
from types import FrameType

import uvicorn
from core_ai.registry import ModelRegistry
from fastapi import FastAPI, HTTPException, Request

from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.browser import open_url
from coding_agent.config.config import SandboxConfig, ensure_spawn_settings
from coding_agent.config.credentials import load_provider_env
from coding_agent.config.paths import symphony_dir
from coding_agent.sandbox.workspaces import E2BWorkspaces, Workspaces
from coding_agent.web.access import Access, BearerToken, LaunchCapability, server_origin
from coding_agent.web.assets import AssetsError, resolve_static
from coding_agent.web.backend import CodingAgentBackend, OpenWorkspaces, mcp_github, run_context
from coding_agent.web.guard import WebGuard
from coding_agent.web.routes import create_web_router
from coding_agent.web.tokens import DEFAULT_TOKEN_FILE, TokenError, read_token
from coding_agent.web.tokens import main as token_main
from core_ai import build_default_registry, default_model_id
from core_server import RunContext, ServerConfig, create_router, install_middlewares

# uvicorn waits this long for open event streams before it stops the server.
# The same wait the old per-session worker processes got to exit.
SHUTDOWN_GRACE_SECONDS = 5
LOOPBACK = "127.0.0.1"


def create_app(
    workspace: Path,
    model: str | None,
    *,
    static: Path,
    origin: str,
    token: str = "",
    access: Access | None = None,
    open_workspaces: OpenWorkspaces | None = None,
) -> FastAPI:
    """The Symphony Web app for ``workspace``, answering only on ``origin`` to what ``access`` admits."""
    access = access or LaunchCapability(token)
    settings = ensure_spawn_settings(workspace)
    github = settings.mcp.servers.get(settings.sandbox.github_server)
    pull_requests = open_workspaces is not None and settings.mcp.enabled and github is not None and github.enabled
    backend = CodingAgentBackend(
        workspace, model, open_workspaces=open_workspaces, open_github=mcp_github if pull_requests else None
    )
    registry = build_default_registry()

    async def resolve_run_context(request: Request, session_id: str | None) -> RunContext:
        # Runs go only to sessions this server holds; opening one claims it first.
        del request
        if session_id is None or session_id not in backend.sessions:
            raise HTTPException(status_code=409, detail="Resume session first")
        return run_context(session_id)

    config = ServerConfig(
        registry=registry,
        model_id=default_model(registry, model or settings.last_model),
        resolve_run_context=resolve_run_context,
    )
    # Composer images live here until the server stops; the agent reads them by path.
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
    # Added last, so it runs first.
    app.add_middleware(WebGuard, origin=origin, access=access)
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
    """The model a new session starts with, as ``build_agent`` picks it; empty with no provider."""
    try:
        return default_model_id(registry, preferred or None)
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="symphony web",
        description="Run Symphony in your local browser, or as a server for the Symphony app",
        epilog="`symphony web token new` writes the access token --server-origin uses.",
    )
    parser.add_argument("--workspace", help="Folder to work in (default: the current folder)")
    parser.add_argument("--model")
    parser.add_argument("--port", type=int, default=0, help="Port to listen on (default: choose a free port)")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument(
        "--executor", choices=("local", "e2b"), default="local",
        help="Where commands and files live: this machine, or one E2B sandbox per session",
    )
    server = parser.add_argument_group("server mode")
    server.add_argument("--server-origin", help="The https origin clients use, such as https://machine.tailnet.ts.net")
    server.add_argument("--host", default=LOOPBACK, help=f"Address to listen on (default: {LOOPBACK})")
    server.add_argument("--token-file", type=Path, help=f"Access token file (default: {DEFAULT_TOKEN_FILE})")
    return parser


def e2b_workspaces(config: SandboxConfig) -> OpenWorkspaces:
    """One E2B sandbox per session, with the template, key and GitHub token this process was started with."""
    template = os.environ.get("SYMPHONY_E2B_TEMPLATE") or config.template

    def open_workspaces(store: JsonlPersistence) -> Workspaces:
        return E2BWorkspaces(
            config.model_copy(update={"template": template}), store, github_token=os.environ.get("GITHUB_TOKEN", "")
        )

    return open_workspaces


def load_service_credential() -> None:
    """Take ``GITHUB_TOKEN`` from the systemd credential ``github-token`` unless the environment has it."""
    folder = os.environ.get("CREDENTIALS_DIRECTORY")
    path = Path(folder, "github-token") if folder else None
    if path is not None and path.is_file():
        os.environ.setdefault("GITHUB_TOKEN", path.read_text(encoding="utf-8").strip())


def main(argv: Sequence[str] | None = None) -> int:
    """``symphony web``: serve until Ctrl-C; the exit status."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["token"]:
        return token_main(arguments[1:])
    parser = build_parser()
    args = parser.parse_args(arguments)
    isolated = args.executor == "e2b"
    if args.server_origin:
        try:
            args.server_origin = server_origin(args.server_origin)
        except ValueError as exc:
            parser.error(f"--server-origin: {exc}")
    elif args.token_file or args.host != LOOPBACK:
        parser.error(f"--token-file and a --host other than {LOOPBACK} need --server-origin")
    if isolated and args.workspace:
        parser.error("--workspace does not apply to --executor e2b; each session clones its own repo")
    token_file = (args.token_file or DEFAULT_TOKEN_FILE).expanduser()
    try:
        static = resolve_static()
        if args.server_origin:
            read_token(token_file)
    except (AssetsError, TokenError) as exc:
        print(f"symphony web: error: {exc}", file=sys.stderr, flush=True)
        return 1
    workspace = symphony_dir() if isolated else Path(args.workspace or ".").expanduser().resolve()
    load_provider_env(workspace)
    open_workspaces = None
    if isolated:
        load_service_credential()
        if not os.environ.get("E2B_API_KEY"):
            print("symphony web: error: --executor e2b needs E2B_API_KEY", file=sys.stderr, flush=True)
            return 1
        if find_spec("e2b") is None:
            print("symphony web: error: install the sandbox extra: symphony-code[e2b]", file=sys.stderr, flush=True)
            return 1
        sandbox = ensure_spawn_settings(workspace).sandbox
        if not sandbox.allowed_repos:
            print("symphony web: error: list at least one repo in sandbox.allowed_repos", file=sys.stderr, flush=True)
            return 1
        open_workspaces = e2b_workspaces(sandbox)
    listener = socket.socket(socket.AF_INET6 if ":" in args.host else socket.AF_INET, socket.SOCK_STREAM)
    # A restarted service must be able to take its fixed port back from closing connections.
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((args.host, args.port))
    # Listen now, so the browser's first request waits in the backlog until uvicorn starts.
    listener.listen()
    port = listener.getsockname()[1]
    token = "" if args.server_origin else secrets.token_urlsafe(32)
    origin = args.server_origin or f"http://{LOOPBACK}:{port}"
    access = BearerToken(token_file) if args.server_origin else LaunchCapability(token)
    app = create_app(workspace, args.model, static=static, origin=origin, access=access, open_workspaces=open_workspaces)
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
    if args.server_origin:
        print(f"Serving {args.host}:{port}; clients sign in with the token in {token_file}", flush=True)
    elif not args.no_browser:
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
