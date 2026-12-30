from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Protocol

from core_ai.types import Message
from pydantic import BaseModel, Field

from core_harness.addons import Addon
from core_harness.events import EventLog
from core_harness.types import UsageTotals

CheckpointStatus = Literal["running", "completed", "failed", "cancelled", "paused"]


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
    async def save_conversation(self, *, session_id: str, messages: List[Message]) -> None: ...

    async def load_conversation(self, *, session_id: str) -> List[Message]: ...

    async def load_resume(self, *, session_id: str) -> tuple[List[Message], List[Message]]: ...

    async def save_checkpoint(self, *, checkpoint: Checkpoint) -> None: ...

    async def load_checkpoint(self, *, session_id: str) -> Optional[Checkpoint]: ...

    async def append_event(self, *, event_type: str, payload: Dict[str, Any]) -> None: ...


class NullPersistence:
    async def save_conversation(self, *, session_id: str, messages: List[Message]) -> None: ...

    async def load_conversation(self, *, session_id: str) -> List[Message]:
        return []

    async def load_resume(self, *, session_id: str) -> tuple[List[Message], List[Message]]:
        return [], []

    async def save_checkpoint(self, *, checkpoint: Checkpoint) -> None: ...

    async def load_checkpoint(self, *, session_id: str) -> Optional[Checkpoint]:
        return None

    async def append_event(self, *, event_type: str, payload: Dict[str, Any]) -> None: ...


class MemoryPersistence:
    """The default store: conversations live as long as the object does. Events are not kept."""

    def __init__(self) -> None:
        self._conversations: Dict[str, List[Message]] = {}
        self._checkpoints: Dict[str, Checkpoint] = {}

    async def save_conversation(self, *, session_id: str, messages: List[Message]) -> None:
        self._conversations[session_id] = [message.model_copy(deep=True) for message in messages]

    async def load_conversation(self, *, session_id: str) -> List[Message]:
        return [message.model_copy(deep=True) for message in self._conversations.get(session_id, [])]

    async def load_resume(self, *, session_id: str) -> tuple[List[Message], List[Message]]:
        return (await self.load_conversation(session_id=session_id),
                await self.load_conversation(session_id=session_id))

    async def save_checkpoint(self, *, checkpoint: Checkpoint) -> None:
        self._checkpoints[checkpoint.session_id] = checkpoint.model_copy(deep=True)

    async def load_checkpoint(self, *, session_id: str) -> Optional[Checkpoint]:
        saved = self._checkpoints.get(session_id)
        return None if saved is None else saved.model_copy(deep=True)

    async def append_event(self, *, event_type: str, payload: Dict[str, Any]) -> None: ...


class PersistenceAddon(Addon):
    name = "persistence"

    def __init__(self, store: Persistence | None = None) -> None:
        self.store = store or NullPersistence()

    def attach(self, harness: Any) -> None:
        harness.persistence = self.store

    def fork_for_child(self, parent_harness: Any) -> "PersistenceAddon":
        return PersistenceAddon(self.store)
