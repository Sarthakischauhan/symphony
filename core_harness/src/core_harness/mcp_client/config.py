"""Which MCP servers to connect to, and where their logs and tokens live."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MCP_SERVER_NAME = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"
McpTransport = Literal["stdio", "sse", "http"]
_TRANSPORT_ALIASES = {"streamable-http": "http", "streamable_http": "http", "streamableHttp": "http"}


def state_dir() -> Path:
    """``$SYMPHONY_HOME/mcp``, or ``~/.symphony/mcp``."""
    override = os.environ.get("SYMPHONY_HOME", "").strip()
    home = Path(override).expanduser().resolve() if override else Path.home() / ".symphony"
    return home / "mcp"


class McpServerConfig(BaseModel):

    model_config = ConfigDict(extra="forbid")

    type: McpTransport | None = None
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    oauth: bool = True
    oauth_scope: str | None = None
    enabled: bool = True
    tools: list[str] | None = None
    connect_timeout_seconds: int = Field(default=30, ge=1)
    timeout_seconds: int = Field(default=120, ge=1)

    @field_validator("type", mode="before")
    @classmethod
    def _transport_alias(cls, value: Any) -> Any:
        return _TRANSPORT_ALIASES.get(value, value) if isinstance(value, str) else value

    @property
    def transport(self) -> McpTransport:
        if self.type is not None:
            return self.type
        return "stdio" if self.command else "http"

    def check(self) -> None:
        if self.transport == "stdio" and not (self.command or "").strip():
            raise ValueError("a stdio MCP server needs a command")
        if self.transport in {"sse", "http"} and not (self.url or "").strip():
            raise ValueError(f"an {self.transport} MCP server needs a url")


class McpConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    servers: dict[str, McpServerConfig] = Field(default_factory=dict)
    max_output_chars: int = Field(default=20000, ge=1)
    oauth_callback_port: int = Field(default=33418, ge=1, le=65535)

    @field_validator("servers")
    @classmethod
    def _valid_servers(cls, servers: dict[str, McpServerConfig]) -> dict[str, McpServerConfig]:
        for name, server in servers.items():
            if not re.match(MCP_SERVER_NAME, name):
                raise ValueError(
                    f"MCP server name {name!r} must be letters, digits, '-' or '_' (max 64)"
                )
            try:
                server.check()
            except ValueError as exc:
                raise ValueError(f"mcp.servers.{name}: {exc}") from None
        return servers
