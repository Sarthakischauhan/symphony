from __future__ import annotations

from typing import Any, Optional

from core_harness import InboxItem, InboxStats


class FakeInbox:
    def __init__(self, pending: int = 0) -> None:
        self.host: Any = None
        self.pokes = 0
        self.pending = pending

    def serve(self, host: Any) -> None:
        self.host = host

    def poke(self) -> None:
        self.pokes += 1

    async def close(self) -> None:
        self.host = None

    async def stats(self, session_id: Optional[str] = None) -> InboxStats:
        return InboxStats(pending=self.pending)

    async def user_items(self, session_id: Optional[str] = None) -> list[InboxItem]:
        return []
