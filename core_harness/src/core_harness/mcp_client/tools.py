"""Expose each connected MCP server's tools as harness tools."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Union

from core_harness.addons import Addon
from core_harness.mcp_client.config import McpConfig, McpServerConfig
from core_harness.mcp_client.manager import McpConnection, McpManager, McpToolInfo, describe_error
from core_harness.tools import Tool

Approval = Union[bool, Callable[[str, McpToolInfo], bool]]
_NAME_LIMIT = 64


class McpToolError(RuntimeError):
    pass


class McpServerTool(Tool):
    """One tool on one server, under the name ``mcp__<server>__<tool>``."""

    def __init__(self, connection: McpConnection, info: McpToolInfo, *, name: str, max_output_chars: int,
                 requires_approval: bool) -> None:
        super().__init__(name=name, description=info.description or info.title or info.name,
                         parameters=info.input_schema or {"type": "object", "properties": {}},
                         parallel=bool(info.read_only), replay_safe=bool(info.read_only),
                         requires_approval=requires_approval)
        self.connection = connection
        self.info = info
        self.max_output_chars = max_output_chars

    async def execute(self, *, sink: Any, args: Dict[str, Any]) -> Any:
        from core_harness.mcp_client.results import convert_result

        del sink
        label = f"{self.connection.name}/{self.info.name}"
        try:
            result = await self.connection.call(self.info.name, args)
        except Exception as exc:
            raise McpToolError(f"{label} failed: {describe_error(exc)}") from None
        content, is_error = convert_result(result, max_chars=self.max_output_chars)
        if is_error:
            raise McpToolError(f"{label} returned an error: {content}")
        return content


class McpAddon(Addon):
    """Connect to MCP servers and keep their tools registered on the harness.

    Servers connect at the first run and stay connected until ``aclose``. A
    server that fails to connect contributes no tools; its state is reported in
    the ``mcp_status`` event and on ``manager``.

    Server logs and OAuth tokens go under ``state_dir`` (``logs/`` and
    ``auth/``), by default ``~/.symphony/mcp``.
    """

    name = "mcp"

    def __init__(self, servers: Union[McpConfig, Mapping[str, Any]], *, workspace: Optional[Path] = None,
                 requires_approval: Approval = False, state_dir: Union[str, Path, None] = None) -> None:
        self.config = servers if isinstance(servers, McpConfig) else McpConfig(servers={
            name: server if isinstance(server, McpServerConfig) else McpServerConfig.model_validate(server)
            for name, server in servers.items()})
        root = None if state_dir is None else Path(state_dir).expanduser().resolve()
        self.manager = McpManager(self.config, workspace=Path(workspace or Path.cwd()),
                                  auth_root=None if root is None else root / "auth",
                                  logs=None if root is None else root / "logs")
        self.requires_approval = requires_approval
        self._harness: Any = None
        self._registered: List[str] = []

    def attach(self, harness: Any) -> None:
        self._harness = harness

    async def prepare(self, **payload: Any) -> None:
        if not self.manager.enabled:
            return
        for connection in self.manager.connections.values():
            connection.start()
        self.manager.started = True
        for connection in self.manager.connections.values():
            await connection.wait_settled(connection.config.connect_timeout_seconds + 5)
        self.sync_tools()
        await payload["emit"]("mcp_status", {"servers": self.manager.summaries()})

    def sync_tools(self) -> None:
        tools = self._harness.tools
        for name in self._registered:
            tools.pop(name, None)
        self._registered = []
        for server, connection in sorted(self.manager.connections.items()):
            if connection.status.state != "connected":
                continue
            for info in sorted(connection.status.tools, key=lambda info: info.name):
                name = _tool_name(server, info.name, tools)
                approval = self.requires_approval
                self._harness.register_tool(McpServerTool(
                    connection, info, name=name, max_output_chars=self.config.max_output_chars,
                    requires_approval=approval(server, info) if callable(approval) else approval))
                self._registered.append(name)

    async def aclose(self) -> None:
        await self.manager.aclose()


def _tool_name(server: str, tool: str, taken: Mapping[str, Tool]) -> str:
    """A name every provider accepts: at most 64 of ``[A-Za-z0-9_-]``, unique."""
    name = re.sub(r"[^A-Za-z0-9_-]", "_", f"mcp__{server}__{tool}")
    if len(name) <= _NAME_LIMIT and name not in taken:
        return name
    digest = hashlib.sha256(f"{server}/{tool}".encode()).hexdigest()[:8]
    return f"{name[:_NAME_LIMIT - 9]}_{digest}"
