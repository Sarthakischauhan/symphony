"""An MCP manager stand-in for tests whose fake agents never reach a server."""

from __future__ import annotations

from typing import Any


class FakeMcp:
    def __init__(self) -> None:
        self.closed = False
        self.started = False

    def start(self) -> None:
        self.started = True

    def summaries(self) -> list[dict[str, Any]]:
        return []

    def get(self, _name: str) -> None:
        return None

    async def aclose(self) -> None:
        self.closed = True


def mcp_fields() -> dict[str, Any]:
    """``mcp`` and ``start_mcp`` for a ``SimpleNamespace`` agent."""
    manager = FakeMcp()
    return {"mcp": manager, "start_mcp": manager.start}
