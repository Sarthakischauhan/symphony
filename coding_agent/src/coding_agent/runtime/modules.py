"""Pluggable module protocol for composing CodingAgent capabilities."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from coding_agent.agent import CodingAgent


class AgentModule(Protocol):
    name: str

    def setup(self, agent: CodingAgent) -> None: ...

    async def aclose(self) -> Any: ...


__all__ = ["AgentModule"]
