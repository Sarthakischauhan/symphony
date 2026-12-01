"""Add-ons: hook objects mounted on a harness, plus the persistence and compaction add-ons."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Protocol

from pydantic import BaseModel, Field

from core_ai.types import Message

from core_harness.context import Compactor, KeepSystemRecentCompactor
from core_harness.events import EventLog
from core_harness.types import HarnessConfig, UsageTotals

HOOKS = ("before_run", "before_turn", "before_tool", "after_turn", "after_run", "on_tool", "on_compact")


class Addon:
    """Harness extension. Every hook is a no-op until overridden.

    ``before_tool`` may return a deny reason; the other hooks observe.
    ``fork_for_child`` decides what a spawned child inherits (default: nothing).
    """

    name: str = ""

    def attach(self, harness: Any) -> None:
        """Called once when the add-on is registered."""

    def fork_for_child(self, parent_harness: Any) -> Optional["Addon"]:
        return None

    async def before_run(self, **payload: Any) -> None: ...

    async def before_turn(self, **payload: Any) -> None: ...

    async def before_tool(self, **payload: Any) -> Optional[str]:
        """Return a reason to deny the tool call, or ``None`` to allow it."""

    async def after_turn(self, **payload: Any) -> None: ...

    async def after_run(self, **payload: Any) -> None:
        """Called after a successful run, before ``CoreHarness.run`` returns."""

    async def on_tool(self, **payload: Any) -> None: ...

    async def on_compact(self, **payload: Any) -> None: ...


# --- persistence ---------------------------------------------------------------------

CheckpointStatus = Literal["running", "completed", "failed", "cancelled"]


class Checkpoint(BaseModel):
    session_id: str
    turn: int
    messages: List[Message] = Field(default_factory=list)
    usage: UsageTotals = Field(default_factory=UsageTotals)
    context_limit: Optional[int] = None
    context_left: Optional[int] = None
    status: CheckpointStatus = "running"
    metadata: Dict[str, Any] = Field(default_factory=dict)


class Persistence(EventLog, Protocol):
    """Conversations, checkpoints, and the event journal."""

    async def save_conversation(self, *, session_id: str, messages: List[Message]) -> None: ...

    async def load_conversation(self, *, session_id: str) -> List[Message]: ...

    async def load_resume(self, *, session_id: str) -> tuple[List[Message], List[Message]]:
        """Visible history and the active model context."""
        ...

    async def save_checkpoint(self, *, checkpoint: Checkpoint) -> None: ...

    async def load_checkpoint(self, *, session_id: str) -> Optional[Checkpoint]: ...

    async def append_event(self, *, event_type: str, payload: Dict[str, Any]) -> None: ...


class NullPersistence:
    """Keeps nothing."""

    async def save_conversation(self, *, session_id: str, messages: List[Message]) -> None: ...

    async def load_conversation(self, *, session_id: str) -> List[Message]:
        return []

    async def load_resume(self, *, session_id: str) -> tuple[List[Message], List[Message]]:
        return [], []

    async def save_checkpoint(self, *, checkpoint: Checkpoint) -> None: ...

    async def load_checkpoint(self, *, session_id: str) -> Optional[Checkpoint]:
        return None

    async def append_event(self, *, event_type: str, payload: Dict[str, Any]) -> None: ...


class PersistenceAddon(Addon):
    """Mount a store as ``harness.persistence``. Children keep ``NullPersistence``."""

    name = "persistence"

    def __init__(self, store: Persistence | None = None) -> None:
        self.store = store or NullPersistence()

    def attach(self, harness: Any) -> None:
        harness.persistence = self.store


# --- compaction ----------------------------------------------------------------------


class CompactionAddon(Addon):
    """Mount a compactor on ``harness.state``; children get a fresh one with the same settings."""

    name = "compaction"

    def __init__(self, compactor: Compactor | None = None, *, keep_recent_tools: int = 32,
                 target_tokens: Optional[int] = None) -> None:
        self.compactor = compactor or KeepSystemRecentCompactor(keep_recent_tools, target_tokens)
        if isinstance(self.compactor, KeepSystemRecentCompactor):
            keep_recent_tools, target_tokens = self.compactor.keep_recent_tools, self.compactor.target_tokens
        self.keep_recent_tools, self.target_tokens = keep_recent_tools, target_tokens

    def attach(self, harness: Any) -> None:
        harness.state.compactor = self.compactor

    def fork_for_child(self, parent_harness: Any) -> "CompactionAddon":
        return CompactionAddon(keep_recent_tools=self.keep_recent_tools, target_tokens=self.target_tokens)


def compaction_from_config(config: HarnessConfig) -> CompactionAddon:
    return CompactionAddon(keep_recent_tools=config.compaction_keep_recent_tools,
                           target_tokens=config.context_target_tokens)
