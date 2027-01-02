"""Capability protocol for local session stores supporting directories, history, and forking."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Collection, Dict, List, Optional, Protocol, runtime_checkable

from core_ai.types import Message


@runtime_checkable
class LocalSessionStore(Protocol):
    root: Path
    client: str
    checkpoint_metadata: Callable[[], Dict[str, Any]]

    def session_dir(self, session_id: str) -> Path: ...

    def history_path(self, session_id: str) -> str: ...

    def checkpoint_goal(self, session_id: str) -> str: ...

    def transcript_message_count(self, session_id: str) -> int: ...

    def session_title(self, session_id: str) -> str: ...

    def title_generated(self, session_id: str) -> bool: ...

    def set_title(self, session_id: str, title: str) -> None: ...

    def session_costs(self, session_id: str) -> dict[str, float]: ...

    def remember_workspace(self, session_id: str, workspace: Path) -> None: ...

    async def list_sessions(self) -> List[Any]: ...

    async def load_transcript(self, *, session_id: str) -> List[Message]: ...

    async def load_events(
        self, *, session_id: str, kinds: Optional[Collection[str]] = None
    ) -> List[tuple[str, Dict[str, Any]]]: ...

    async def load_children(self, *, parent_session_id: str) -> List[Dict[str, Any]]: ...

    async def list_fork_checkpoints(self, session_id: str) -> List[Dict[str, Any]]: ...

    async def fork_session(self, session_id: str, checkpoint_id: Optional[int] = None) -> tuple[str, int]: ...


def as_local_store(persistence: object) -> Optional[LocalSessionStore]:
    return persistence if isinstance(persistence, LocalSessionStore) else None


__all__ = ["LocalSessionStore", "as_local_store"]
