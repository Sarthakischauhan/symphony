"""``symphony`` as a local server and a terminal client, the way opencode runs.

``symphony`` binds a loopback port, starts the native terminal client
(``coding_agent/native-tui``, built with Vercel's ``tui``) as a child process
on this terminal, and serves the agent API to it until the client exits. The
client reads the session's events over SSE and sends prompts, answers and
interrupts over HTTP: the same routes ``symphony web`` serves the browser.

``symphony serve`` runs the API alone and prints the URL a client attaches
with; ``symphony attach URL`` starts a client against it.

While the client owns the terminal, this process writes its own output and
logs to ``~/.symphony/logs/server.log``.
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

URL_ENV = "SYMPHONY_SERVER_URL"
TOKEN_ENV = "SYMPHONY_SERVER_TOKEN"
CLIENT_ENV = "SYMPHONY_TUI_BIN"
LOOPBACK = "127.0.0.1"
NODE_MAJOR = 24
# coding_agent/native-tui in a source checkout.
SOURCE = Path(__file__).resolve().parents[2] / "native-tui"
# Where a platform wheel carries the compiled client, with scriptc's libnode pack beside it in
# `libnode/` for the Node island that draws generate_ui cards.
PACKAGED = Path(__file__).resolve().parent / "native" / "symphony-tui"
LIBNODE_ENV = "SCRIPTC_LIBNODE"


def _node_major(node: str) -> int:
    try:
        version = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    match = re.match(r"v(\d+)\.", version.strip())
    return int(match.group(1)) if match else 0


def client_command(source: Path = SOURCE, packaged: Path = PACKAGED) -> Optional[list[str]]:
    """How to start the native client, or None when none is available here.

    In order: ``SYMPHONY_TUI_BIN``; a compiled client in the package; the
    checkout's compiled ``native-tui/dist/symphony-tui``; the checkout's
    TypeScript under Node 24 or later once its dependencies are installed.
    """
    explicit = os.environ.get(CLIENT_ENV, "").strip()
    if explicit:
        return [explicit]
    for binary in (packaged, source / "dist" / "symphony-tui"):
        if binary.is_file() and os.access(binary, os.X_OK):
            return [str(binary)]
    entry = source / "src" / "main.ts"
    node = shutil.which("node")
    if node and entry.is_file() and (source / "node_modules" / "tui").is_dir() and _node_major(node) >= NODE_MAJOR:
        return [node, str(entry)]
    return None


def island_env(command: Sequence[str]) -> dict[str, str]:
    """``SCRIPTC_LIBNODE`` for a compiled client with a libnode pack beside it, unless already set.

    A binary built in a checkout records that checkout's pack; a packaged one is moved after its
    build, so it is told where its own pack is. Without one, cards are drawn as a short note.
    """
    if not command or os.environ.get(LIBNODE_ENV):
        return {}
    pack = Path(command[0]).parent / "libnode"
    return {LIBNODE_ENV: str(pack)} if (pack / "manifest.json").is_file() else {}


def _log_file() -> Path:
    from coding_agent.config.paths import symphony_dir

    folder = symphony_dir() / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "server.log"


class LocalServer:
    """The agent API for one workspace on a free loopback port, with its per-launch token."""

    def __init__(self, workspace: Path, model: Optional[str], *, port: int = 0, client: str = "tui",
                 options: Optional[dict[str, Any]] = None) -> None:
        self.workspace = workspace
        self.model = model
        self.client = client
        self.options = options
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind((LOOPBACK, port))
        # Listen now: a client's first request waits in the backlog until uvicorn starts,
        # so the client can start (and paint) while the app is still being built.
        self.listener.listen()
        self.origin = f"http://{LOOPBACK}:{self.listener.getsockname()[1]}"
        self.token = secrets.token_urlsafe(32)
        self._server = None
        self._stopping = False

    @property
    def server(self):  # type: ignore[no-untyped-def]
        """The uvicorn server, built on first use: FastAPI, the registry and the backend load here."""
        if self._server is None:
            import uvicorn

            from coding_agent.web.server import SHUTDOWN_GRACE_SECONDS, Server, create_app

            app = create_app(
                self.workspace, self.model, static=None, origin=self.origin, token=self.token, client=self.client,
                options=self.options,
            )
            # No access log: request URLs can carry the token.
            self._server = Server(
                uvicorn.Config(app, log_level="warning", access_log=False, timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS),
                backend=app.state.backend,
            )
            self._server.should_exit = self._stopping
        return self._server

    @property
    def url(self) -> str:
        """The address a client attaches with; the token stays in the fragment."""
        return f"{self.origin}/#{self.token}"

    def client_env(self) -> dict[str, str]:
        return {**os.environ, URL_ENV: self.origin, TOKEN_ENV: self.token}

    def run(self) -> None:
        """Serve until ``stop``; Ctrl-C and SIGTERM stop it gracefully."""
        try:
            self.server.run(sockets=[self.listener])
        finally:
            self.listener.close()

    def stop(self) -> None:
        self._stopping = True
        if self._server is not None:
            self._server.should_exit = True


def run_with_client(workspace: Path, model: Optional[str], command: Sequence[str], *,
                    session: Optional[str] = None, pick: Optional[Path] = None,
                    options: Optional[dict[str, Any]] = None, onboard: bool = False,
                    ask_update: Optional[tuple[str, str, Path]] = None) -> int:
    """Serve ``workspace`` to a native client on this terminal until it exits; its exit status.

    ``session`` opens that saved session. ``pick`` starts the client on the resume picker; a session it
    picks from another workspace is written to that file instead, for the caller to serve from there.
    ``options`` are this launch's agent options; ``onboard`` starts on the provider wizard, for a first run
    with no provider configured.
    """
    from coding_agent.config.credentials import load_provider_env

    load_provider_env(workspace)
    server = LocalServer(workspace, model, options=options)
    env = server.client_env()
    env.update(island_env(command))
    if onboard:
        env["SYMPHONY_TUI_ONBOARD"] = "1"
    if ask_update is not None:
        # Only the update question: the client writes "yes" or "no" to the file and exits.
        current, latest, answer = ask_update
        env["SYMPHONY_TUI_UPDATE"] = f"{current} {latest}"
        env["SYMPHONY_TUI_UPDATE_ANSWER"] = str(answer)
    if session:
        env["SYMPHONY_TUI_SESSION"] = session
    if pick is not None:
        env["SYMPHONY_TUI_PICK"] = str(pick)
    child = subprocess.Popen([*command], env=env, cwd=workspace)
    # The client owns the terminal from here: send this process's output to the log.
    log = open(_log_file(), "a", buffering=1, encoding="utf-8")
    for stream in (sys.stdout, sys.stderr):
        stream.flush()
    os.dup2(log.fileno(), 1)
    os.dup2(log.fileno(), 2)

    def watch() -> None:
        child.wait()
        server.stop()

    threading.Thread(target=watch, name="symphony-client", daemon=True).start()

    def forward(signum: int, _frame: object) -> None:
        if child.poll() is None:
            child.send_signal(signum)
        server.stop()

    previous = {signum: signal.signal(signum, forward) for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    try:
        server.run()
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
        if child.poll() is None:
            child.terminate()
        log.close()
    return child.wait()


def ask_update_with_client(command: Sequence[str], current: str, latest: str) -> bool:
    """The startup update question, drawn by the native client: True to install ``latest``."""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="symphony-update-") as folder:
        answer = Path(folder) / "answer"
        run_with_client(Path.cwd(), None, command, ask_update=(current, latest, answer))
        return answer.is_file() and answer.read_text(encoding="utf-8").strip() == "yes"


def resume_with_client(workspace: Path, model: Optional[str], command: Sequence[str], *,
                       options: Optional[dict[str, Any]] = None) -> int:
    """``symphony --resume``: the native resume picker, then the session it picks, in that session's workspace."""
    import tempfile

    from coding_agent.addons.persistence.jsonl import JsonlPersistence, sessions_dir

    with tempfile.TemporaryDirectory(prefix="symphony-pick-") as folder:
        pick = Path(folder) / "session"
        status = run_with_client(workspace, model, command, pick=pick, options=options)
        chosen = pick.read_text(encoding="utf-8").strip() if pick.is_file() else ""
    if not chosen:
        return status
    saved = JsonlPersistence(sessions_dir(client="tui")).session_workspace(chosen)
    target = Path(saved).resolve() if saved else workspace
    if not target.is_dir():
        print(f"symphony: session workspace no longer exists: {target}", file=sys.__stderr__)
        return 2
    return run_with_client(target, model, command, session=chosen, options=options)


def parse_attach_url(url: str, env: Optional[dict[str, str]] = None) -> tuple[str, str]:
    """``(origin, token)`` from ``http://127.0.0.1:<port>/#<token>``; the token may come from the environment."""
    parts = urlsplit(url.strip())
    if parts.scheme != "http" or parts.hostname != LOOPBACK or parts.port is None:
        raise ValueError(f"the URL must be http://{LOOPBACK}:<port>, as `symphony serve` prints it")
    token = parts.fragment or (env if env is not None else os.environ).get(TOKEN_ENV, "")
    if not token:
        raise ValueError(f"the URL needs its #token, or set {TOKEN_ENV}")
    return f"http://{LOOPBACK}:{parts.port}", token


def serve_main(argv: Sequence[str] | None = None) -> int:
    """``symphony serve``: the agent API alone, until Ctrl-C."""
    parser = argparse.ArgumentParser(prog="symphony serve", description="Run the Symphony server for terminal clients")
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--model")
    parser.add_argument("--port", type=int, default=0, help="Local port (default: choose a free port)")
    args = parser.parse_args(argv)
    from coding_agent.config.credentials import load_provider_env

    workspace = Path(args.workspace).expanduser().resolve()
    load_provider_env(workspace)
    server = LocalServer(workspace, args.model, port=args.port)
    print(f"Symphony server listening on {server.origin}", flush=True)
    print(f"Attach a terminal: symphony attach {server.url}", flush=True)
    server.run()
    return 0


def attach_main(argv: Sequence[str] | None = None) -> int:
    """``symphony attach URL``: a native client against a running server."""
    parser = argparse.ArgumentParser(prog="symphony attach", description="Open a terminal client on a running server")
    parser.add_argument("url", help="http://127.0.0.1:<port>/#<token>, as `symphony serve` prints it")
    args = parser.parse_args(argv)
    try:
        origin, token = parse_attach_url(args.url)
    except ValueError as exc:
        parser.error(str(exc))
    command = client_command()
    if command is None:
        print(_missing_client_hint(), file=sys.stderr)
        return 1
    return subprocess.run([*command], env={**os.environ, URL_ENV: origin, TOKEN_ENV: token}).returncode


def _missing_client_hint() -> str:
    return (
        "symphony: the native terminal client is not built. In a checkout run "
        f"`npm ci && npm run build` in {SOURCE} (needs Node {NODE_MAJOR}+ and clang), "
        "or use `symphony --classic`."
    )


__all__ = [
    "LocalServer",
    "attach_main",
    "client_command",
    "parse_attach_url",
    "run_with_client",
    "serve_main",
]
