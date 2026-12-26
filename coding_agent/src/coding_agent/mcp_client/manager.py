"""Connections to the MCP servers named in ``mcp.servers``.

Each server runs in its own long-lived asyncio task. The SDK's transports and
``ClientSession`` are anyio context managers whose cancel scopes must be
entered and exited by the same task, so the task opens them, marks the server
connected, then waits for a stop signal. Tool calls from other tasks go
through the live ``ClientSession``.

Every state change is reported to ``on_change`` (the agent forwards it as the
``mcp_status`` control-plane event), so clients never poll.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, Iterable, List, Literal, Optional

from coding_agent.config.config import McpConfig, McpServerConfig
from coding_agent.config.paths import symphony_dir

if TYPE_CHECKING:
    import mcp_types as types
    from mcp.client.session import ClientSession

    from coding_agent.mcp_client.auth import OAuthSession

# The SDK costs ~400 ms to import, so it loads on the first connect, never at
# agent import: a session with no MCP servers configured never pays for it.
Opener = Callable[[str], Awaitable[None]]


class NeedsAuth(Exception):
    """The server wants an OAuth sign-in and this connect may not start one."""

State = Literal["disabled", "connecting", "connected", "needs_auth", "failed", "stopped"]
ChangeHandler = Callable[["McpServerStatus"], Awaitable[None]]

# The SDK logs OAuth and transport failures with tracebacks. Symphony reports
# them as server status instead, and a stray stderr write would tear the TUI.
logging.getLogger("mcp").addHandler(logging.NullHandler())

_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_STDERR_TAIL = 2000


def expand_env(value: str, environ: Optional[Dict[str, str]] = None) -> str:
    """Expand ``${VAR}`` and ``${VAR:-default}``. Unset variables become ``""``."""
    env = os.environ if environ is None else environ
    return _ENV_REF.sub(lambda m: env.get(m.group(1)) or (m.group(2) or ""), value)


def log_dir() -> Path:
    return symphony_dir() / "mcp" / "logs"


def root_cause(exc: BaseException) -> BaseException:
    """The first leaf of an exception group, else the exception itself."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def describe_error(exc: BaseException) -> str:
    import httpx

    leaf = root_cause(exc)
    if isinstance(leaf, NeedsAuth):
        return str(leaf)
    if isinstance(leaf, (TimeoutError, asyncio.TimeoutError)):
        return "timed out"
    status = leaf.response.status_code if isinstance(leaf, httpx.HTTPStatusError) else None
    text = str(leaf).strip() or type(leaf).__name__
    if status:
        text = f"HTTP {status}: {text}" if str(status) not in text else text
    return text.splitlines()[0][:300]


def _wants_auth(exc: BaseException) -> bool:
    return isinstance(root_cause(exc), NeedsAuth)


@dataclass(frozen=True)
class McpToolInfo:
    name: str
    description: str = ""
    title: str = ""
    input_schema: Dict[str, Any] = field(default_factory=dict)
    read_only: Optional[bool] = None
    destructive: Optional[bool] = None

    @classmethod
    def from_tool(cls, tool: "types.Tool") -> "McpToolInfo":
        annotations = tool.annotations
        return cls(
            name=tool.name,
            description=(tool.description or "").strip(),
            title=tool.title or (annotations.title if annotations else None) or "",
            input_schema=dict(tool.input_schema or {}),
            read_only=annotations.read_only_hint if annotations else None,
            destructive=annotations.destructive_hint if annotations else None,
        )

    def summary(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "read_only": self.read_only,
            "destructive": self.destructive,
        }


@dataclass
class McpServerStatus:
    name: str
    transport: str
    target: str
    state: State = "stopped"
    error: str = ""
    tools: List[McpToolInfo] = field(default_factory=list)
    server_name: str = ""
    server_version: str = ""
    instructions: str = ""
    connected_at: Optional[float] = None
    authorize_url: str = ""

    def summary(self) -> Dict[str, Any]:
        """The JSON shape clients see in ``mcp_status`` events."""
        return {
            "name": self.name,
            "transport": self.transport,
            "target": self.target,
            "state": self.state,
            "error": self.error,
            "server_name": self.server_name,
            "server_version": self.server_version,
            "tool_count": len(self.tools),
            "tools": [tool.summary() for tool in self.tools],
            "authorize_url": self.authorize_url,
        }


class McpConnection:
    """One server: connect, list tools, call tools, stop."""

    def __init__(
        self,
        name: str,
        config: McpServerConfig,
        *,
        workspace: Path,
        oauth_port: int,
        on_change: Optional[ChangeHandler] = None,
        opener: Optional[Opener] = None,
        auth_root: Optional[Path] = None,
        logs: Optional[Path] = None,
        client_version: str = "",
    ) -> None:
        self.name = name
        self.config = config
        self.workspace = workspace
        self.oauth_port = oauth_port
        self.on_change = on_change
        self.opener = opener
        self.auth_root = auth_root
        self.logs = logs or log_dir()
        self.client_version = client_version
        target = config.command if config.transport == "stdio" else config.url
        if config.transport == "stdio" and config.args:
            target = " ".join([config.command or "", *config.args])
        self.status = McpServerStatus(
            name=name,
            transport=config.transport,
            target=str(target or ""),
            state="stopped" if config.enabled else "disabled",
        )
        self.session: Optional["ClientSession"] = None
        self._task: Optional[asyncio.Task[None]] = None
        self._stop: Optional[asyncio.Event] = None
        self._settled: Optional[asyncio.Event] = None
        self._refresh_task: Optional[asyncio.Task[None]] = None
        self._oauth: Optional["OAuthSession"] = None
        # The streamable HTTP transport reports any HTTP error as a generic
        # JSON-RPC error, so the status comes from a response hook instead.
        self._http_status: Optional[int] = None

    # -- lifecycle -----------------------------------------------------------

    @property
    def stderr_path(self) -> Path:
        return self.logs / f"{self.name}.log"

    async def _set(self, **changes: Any) -> None:
        for key, value in changes.items():
            setattr(self.status, key, value)
        if self.on_change is not None:
            try:
                await self.on_change(self.status)
            except Exception:
                pass

    def start(self, *, interactive: bool = False) -> None:
        """Begin connecting in the background. A no-op while a connect is live."""
        if not self.config.enabled:
            return
        if self._task is not None and not self._task.done():
            return
        self._stop = asyncio.Event()
        self._settled = asyncio.Event()
        self.status.state = "connecting"
        self.status.error = ""
        self._task = asyncio.create_task(self._run(interactive), name=f"mcp:{self.name}")

    async def wait_settled(self, timeout: Optional[float] = None) -> McpServerStatus:
        """Wait until the current connect attempt has succeeded or failed."""
        if self._settled is not None and self.status.state == "connecting":
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._settled.wait(), timeout)
        return self.status

    async def stop(self) -> None:
        task, self._task = self._task, None
        if self._refresh_task is not None:
            self._refresh_task.cancel()
        if task is None:
            if self.status.state != "disabled":
                await self._set(state="stopped", error="", tools=[])
            return
        if self._stop is not None:
            self._stop.set()
        try:
            await asyncio.wait_for(asyncio.shield(task), 10)
        except asyncio.TimeoutError:
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
        except BaseException:
            pass

    async def restart(self, *, interactive: bool = False) -> None:
        await self.stop()
        self.start(interactive=interactive)

    def _transport(self) -> contextlib.AbstractAsyncContextManager[Any]:
        from mcp.client.sse import sse_client
        from mcp.client.stdio import StdioServerParameters, stdio_client
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        config = self.config
        if config.transport == "stdio":
            env = {key: expand_env(value) for key, value in config.env.items()}
            cwd = Path(expand_env(config.cwd)).expanduser() if config.cwd else self.workspace
            if not cwd.is_absolute():
                cwd = self.workspace / cwd
            params = StdioServerParameters(
                command=expand_env(config.command or ""),
                args=[expand_env(arg) for arg in config.args],
                env=env or None,
                cwd=str(cwd),
            )
            self.logs.mkdir(parents=True, exist_ok=True)
            errlog = self.stderr_path.open("w", encoding="utf-8", errors="replace")
            return _closing_after(stdio_client(params, errlog=errlog), errlog)
        url = expand_env(config.url or "")
        headers = {key: expand_env(value) for key, value in config.headers.items()}
        auth = None
        has_auth_header = any(key.lower() == "authorization" for key in headers)
        if config.oauth and not has_auth_header:
            auth = self._oauth.provider if self._oauth is not None else None
        if config.transport == "sse":
            def factory(**kwargs: Any) -> Any:
                return self._watch(create_mcp_http_client(**kwargs))

            return sse_client(
                url, headers=headers or None, auth=auth,
                timeout=config.connect_timeout_seconds, httpx_client_factory=factory,
            )
        client = self._watch(create_mcp_http_client(headers=headers or None, auth=auth))
        return _owning_client(streamable_http_client(url, http_client=client), client)

    def _watch(self, client: Any) -> Any:
        async def record(response: Any) -> None:
            if response.status_code >= 400:
                self._http_status = response.status_code

        client.event_hooks["response"] = [*client.event_hooks.get("response", []), record]
        return client

    async def _run(self, interactive: bool) -> None:
        import mcp_types as types
        from mcp.client.session import ClientSession

        from coding_agent.mcp_client.auth import OAuthSession

        config = self.config
        if config.transport != "stdio" and config.oauth:
            self._oauth = OAuthSession(
                self.name,
                expand_env(config.url or ""),
                port=self.oauth_port,
                scope=config.oauth_scope,
                interactive=interactive,
                opener=self.opener,
                on_authorize_url=lambda url: self._set(authorize_url=url),
                root=self.auth_root,
            )
        self._http_status = None
        await self._set(state="connecting", error="", authorize_url="")
        # A sign-in waits on the browser, so it gets the login timeout instead.
        budget = None if interactive else config.connect_timeout_seconds
        try:
            async with contextlib.AsyncExitStack() as stack:
                read, write = await stack.enter_async_context(self._transport())
                session = await stack.enter_async_context(ClientSession(
                    read, write,
                    message_handler=self._on_message,
                    client_info=types.Implementation(name="symphony", version=self.client_version or "0"),
                ))
                async with asyncio.timeout(budget):
                    init = await session.initialize()
                    tools = await self._list_tools(session)
                self.session = session
                await self._set(
                    state="connected",
                    error="",
                    tools=tools,
                    server_name=init.server_info.name if init.server_info else "",
                    server_version=init.server_info.version if init.server_info else "",
                    instructions=(init.instructions or "").strip(),
                    connected_at=time.time(),
                    authorize_url="",
                )
                assert self._settled is not None and self._stop is not None
                self._settled.set()
                await self._stop.wait()
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001 - every transport failure lands here
            if self._stop is not None and self._stop.is_set():
                pass
            elif _wants_auth(exc):
                await self._set(state="needs_auth", error="sign-in required", tools=[])
            else:
                await self._set(state="failed", error=self._error_text(exc), tools=[])
        finally:
            self.session = None
            if self._oauth is not None:
                await self._oauth.close()
                self._oauth = None
            if self._settled is not None:
                self._settled.set()
            if self._stop is not None and self._stop.is_set():
                await self._set(state="stopped", error="", tools=[])
            elif self.status.state == "connected":
                # The transport closed on its own (server exited, network dropped).
                await self._set(state="failed", error="connection closed", tools=[])

    def _error_text(self, exc: BaseException) -> str:
        text = describe_error(exc)
        status = self._http_status
        if status in (401, 403):
            hint = (
                "the server does not offer an OAuth sign-in; set an Authorization header"
                if self.config.oauth and not self._has_auth_header()
                else "check the server's Authorization header or token"
            )
            return f"HTTP {status} unauthorized · {hint} ({text})"
        if status and f"HTTP {status}" not in text:
            text = f"HTTP {status}: {text}"
        if self.config.transport == "stdio":
            tail = self.stderr_tail()
            if tail:
                text = f"{text} · stderr: {tail.splitlines()[-1][:200]}"
        return text

    def _has_auth_header(self) -> bool:
        return any(key.lower() == "authorization" for key in self.config.headers)

    def stderr_tail(self) -> str:
        try:
            with self.stderr_path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - _STDERR_TAIL))
                return handle.read().decode("utf-8", "replace").strip()
        except OSError:
            return ""

    async def _list_tools(self, session: "ClientSession") -> List[McpToolInfo]:
        import mcp_types as types

        tools: List[McpToolInfo] = []
        cursor: Optional[str] = None
        for _ in range(100):
            params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
            result = await session.list_tools(params=params)
            tools.extend(McpToolInfo.from_tool(tool) for tool in result.tools)
            cursor = result.next_cursor
            if not cursor:
                break
        allowed = self.config.tools
        if allowed is not None:
            tools = [tool for tool in tools if tool.name in allowed]
        return tools

    async def _on_message(self, message: Any) -> None:
        import mcp_types as types

        if isinstance(message, types.ToolListChangedNotification):
            # Not from inside the handler: a request here would wait on the
            # very receive loop that is delivering this notification.
            self._refresh_task = asyncio.create_task(self.refresh_tools())

    async def refresh_tools(self) -> None:
        session = self.session
        if session is None:
            return
        try:
            tools = await self._list_tools(session)
        except Exception:
            return
        await self._set(tools=tools)

    # -- calls ---------------------------------------------------------------

    def tool(self, name: str) -> Optional[McpToolInfo]:
        return next((tool for tool in self.status.tools if tool.name == name), None)

    async def call(self, tool: str, arguments: Dict[str, Any]) -> "types.CallToolResult":
        session = self.session
        if session is None:
            raise RuntimeError(f"MCP server {self.name!r} is not connected ({self.status.state})")
        return await session.call_tool(
            tool, arguments, read_timeout_seconds=float(self.config.timeout_seconds)
        )


@contextlib.asynccontextmanager
async def _closing_after(inner: Any, handle: Any):  # type: ignore[no-untyped-def]
    try:
        async with inner as streams:
            yield streams
    finally:
        handle.close()


@contextlib.asynccontextmanager
async def _owning_client(inner: Any, client: Any):  # type: ignore[no-untyped-def]
    async with client:
        async with inner as streams:
            yield streams


class McpManager:
    """All configured servers. ``start`` is idempotent and never blocks on a connect."""

    def __init__(
        self,
        config: McpConfig,
        *,
        workspace: Path,
        on_change: Optional[Callable[[List[Dict[str, Any]]], Awaitable[None]]] = None,
        opener: Optional[Opener] = None,
        auth_root: Optional[Path] = None,
        logs: Optional[Path] = None,
    ) -> None:
        self.config = config
        self.workspace = Path(workspace)
        self.on_change = on_change
        self.opener = opener
        self.auth_root = auth_root
        self.logs = logs
        self.started = False
        self._apply_lock = asyncio.Lock()
        version = _client_version()
        self.connections: Dict[str, McpConnection] = {
            name: McpConnection(
                name,
                server,
                workspace=self.workspace,
                oauth_port=config.oauth_callback_port,
                on_change=self._changed,
                opener=opener,
                auth_root=auth_root,
                logs=logs,
                client_version=version,
            )
            for name, server in config.servers.items()
        }

    @property
    def enabled(self) -> bool:
        return self.config.enabled and bool(self.connections)

    async def _changed(self, _status: McpServerStatus) -> None:
        if self.on_change is not None:
            await self.on_change(self.summaries())

    def summaries(self) -> List[Dict[str, Any]]:
        return [connection.status.summary() for connection in self.connections.values()]

    def statuses(self) -> List[McpServerStatus]:
        return [connection.status for connection in self.connections.values()]

    def get(self, name: str) -> Optional[McpConnection]:
        return self.connections.get(name)

    def start(self) -> None:
        if self.started or not self.config.enabled:
            return
        self.started = True
        for connection in self.connections.values():
            connection.start()

    async def apply(self, config: McpConfig) -> list[str]:
        """Replace the server set from saved settings and connect additions.

        Unchanged servers keep their live connections when MCP stays enabled.
        Replaced servers release their resources before their replacement starts.
        """
        async with self._apply_lock:
            return await self._apply(config)

    async def _apply(self, config: McpConfig) -> list[str]:
        if self.config.oauth_callback_port != config.oauth_callback_port:
            raise ValueError("changing the MCP OAuth callback port requires a restart")
        previous = self.connections
        version = _client_version()
        retained: Dict[str, McpConnection] = {}
        pending: list[McpConnection] = []
        for name, server in config.servers.items():
            current = previous.get(name)
            if current is not None and current.config == server:
                retained[name] = current
                continue
            pending.append(McpConnection(
                name,
                server,
                workspace=self.workspace,
                oauth_port=config.oauth_callback_port,
                on_change=self._changed,
                opener=self.opener,
                auth_root=self.auth_root,
                logs=self.logs,
                client_version=version,
            ))
        removed = [connection for name, connection in previous.items() if retained.get(name) is not connection]
        was_enabled = self.config.enabled
        self.connections = {**retained, **{connection.name: connection for connection in pending}}
        self.config = config
        if removed:
            await asyncio.gather(*(connection.stop() for connection in removed), return_exceptions=True)
        started: list[str] = []
        if config.enabled and (self.started or not was_enabled or removed or pending):
            self.started = True
            for connection in (*retained.values(), *pending):
                if connection.status.state in {"stopped", "failed"}:
                    connection.start()
                    started.append(connection.name)
        elif not config.enabled:
            await asyncio.gather(
                *(connection.stop() for connection in self.connections.values()),
                return_exceptions=True,
            )
            self.started = False
        if self.on_change is not None:
            await self.on_change(self.summaries())
        return started

    async def wait_settled(self, timeout: Optional[float] = None) -> None:
        connections = [c for c in self.connections.values() if c.status.state == "connecting"]
        if connections:
            await asyncio.gather(*(c.wait_settled(timeout) for c in connections))

    async def ready(self, name: str) -> McpConnection:
        """The named connection, once its current connect attempt has settled."""
        connection = self.connections.get(name)
        if connection is None:
            known = ", ".join(sorted(self.connections)) or "none configured"
            raise KeyError(f"unknown MCP server {name!r} (servers: {known})")
        self.start()
        await connection.wait_settled(connection.config.connect_timeout_seconds + 5)
        return connection

    async def reconnect(self, name: str, *, interactive: bool = False) -> McpServerStatus:
        connection = self.connections[name]
        self.started = True
        await connection.restart(interactive=interactive)
        return connection.status

    async def login(self, name: str, *, timeout: float = 300.0) -> McpServerStatus:
        """Reconnect with the browser sign-in allowed, and wait for the outcome."""
        connection = self.connections[name]
        if connection.config.transport == "stdio":
            raise ValueError(f"{name} is a stdio server; it has no sign-in")
        await self.reconnect(name, interactive=True)
        return await connection.wait_settled(timeout)

    def logout(self, name: str) -> bool:
        from coding_agent.mcp_client.auth import FileTokenStorage

        connection = self.connections[name]
        storage = FileTokenStorage(name, expand_env(connection.config.url or ""), connection.auth_root)
        return storage.clear()

    async def aclose(self) -> None:
        await asyncio.gather(
            *(connection.stop() for connection in self.connections.values()),
            return_exceptions=True,
        )
        self.started = False

    def names(self) -> Iterable[str]:
        return self.connections.keys()


def _client_version() -> str:
    try:
        from importlib.metadata import version

        return version("symphony-code")
    except Exception:
        return ""
