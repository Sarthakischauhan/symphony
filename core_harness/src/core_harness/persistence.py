from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Protocol

from core_ai.types import Message
from pydantic import BaseModel, Field

from core_harness.addons import Addon
from core_harness.events import EventLog
from core_harness.types import UsageTotals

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


class PersistenceAddon(Addon):
    name = "persistence"

    def __init__(self, store: Persistence | None = None) -> None:
        self.store = store or NullPersistence()

    def attach(self, harness: Any) -> None:
        harness.persistence = self.store
