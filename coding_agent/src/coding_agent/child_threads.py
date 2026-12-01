"""What a client may do with each subagent: the agent decides, clients render it.

The TUI, stdio and web clients ask the agent rather than working out a child's
state from events. A child takes a user reply only while it runs; a finished
child is forked into a new conversation instead of being restarted.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from core_ai.types import Content
from core_harness import CoreHarness
from core_harness.addons.subagent.background import (
    ChildFinished,
    UnknownChild,
    child_snapshots,
    reply_to_child,
)

from coding_agent.addons.persistence import JsonlPersistence

__all__ = ["ChildFinished", "ChildRunning", "ChildThread", "ChildThreads", "UnknownChild"]


@dataclass(frozen=True)
class ChildThread:
    """One subagent of the current session and the actions it allows."""

    child_id: str
    session_id: str
    label: str
    status: str
    can_reply: bool
    can_fork: bool


class ChildRunning(RuntimeError):
    """A fork was asked for while the child is still running."""


class ChildThreads:
    """Subagent queries and user actions, mixed into ``CodingAgent``.

    Children started in this process report ``can_reply``/``can_fork`` from
    the harness snapshot. Children of a resumed session come from the session
    store: they cannot run, so they can be forked once a turn was saved. A
    stored child that was running when its process ended reads ``interrupted``.
    """

    harness: CoreHarness
    session_id: str
    session_store: Optional[JsonlPersistence]

    def _live_children(self) -> dict[str, dict[str, Any]]:
        return {snapshot["child_id"]: snapshot for snapshot in child_snapshots(self.harness)
                if snapshot["parent_session_id"] == self.session_id}

    async def _stored_children(self) -> dict[str, dict[str, Any]]:
        store = self.session_store
        if store is None:
            return {}
        stored = await store.load_children(parent_session_id=self.session_id)
        return {str(item["child_id"]): item for item in stored}

    async def _stored_thread(self, child_id: str, stored: dict[str, Any]) -> ChildThread:
        status = str(stored.get("status") or "")
        session_id = str(stored.get("child_session_id") or child_id)
        store = self.session_store
        can_fork = False
        if store is not None:
            try:
                can_fork = bool(await store.list_fork_checkpoints(session_id))
            except ValueError:
                # No journal for the child yet, or a session that cannot be resumed.
                can_fork = False
        return ChildThread(
            child_id=child_id, session_id=session_id, label=str(stored.get("label") or ""),
            status="interrupted" if status == "running" else status,
            can_reply=False, can_fork=can_fork,
        )

    @staticmethod
    def _live_thread(snapshot: dict[str, Any]) -> ChildThread:
        return ChildThread(
            child_id=snapshot["child_id"], session_id=snapshot["session_id"], label=snapshot["label"],
            status=snapshot["status"], can_reply=snapshot["can_reply"], can_fork=snapshot["can_fork"],
        )

    async def child_threads(self) -> list[ChildThread]:
        """Every child of the current session, in spawn order."""
        live = self._live_children()
        stored = await self._stored_children()
        threads = [self._live_thread(live[child_id]) if child_id in live
                   else await self._stored_thread(child_id, item)
                   for child_id, item in stored.items()]
        return threads + [self._live_thread(item) for child_id, item in live.items() if child_id not in stored]

    async def child_thread(self, child_id: str) -> ChildThread:
        """One child of the current session. Raises ``UnknownChild``."""
        live = self._live_children().get(child_id)
        if live is not None:
            return self._live_thread(live)
        stored = (await self._stored_children()).get(child_id)
        if stored is None:
            raise UnknownChild(f"No subagent {child_id} in this conversation.")
        return await self._stored_thread(child_id, stored)

    async def message_child(self, child_id: str, message: Content) -> None:
        """Send a user reply into a running child's current run.

        A finished child is never restarted: ``ChildFinished`` tells the
        client to fork it instead. Raises ``UnknownChild`` for an id that is
        not a child of this session.
        """
        if not message:
            raise ValueError("message cannot be empty")
        thread = await self.child_thread(child_id)
        if not thread.can_reply:
            raise ChildFinished("Subagent has finished; fork it to continue.")
        reply_to_child(self.harness, child_id, message)

    async def fork_child(self, child_id: str, checkpoint_id: int | None = None) -> tuple[str, int]:
        """Copy a finished child's conversation into a new top-level session.

        Returns ``(new_session_id, checkpoint_id)`` from the store's
        ``fork_session``, the same path ``/fork`` uses for the parent.
        """
        thread = await self.child_thread(child_id)
        if thread.can_reply:
            raise ChildRunning("Subagent is still running; fork it after it finishes.")
        store = self.session_store
        if store is None:
            raise ValueError("This session cannot be forked.")
        return await store.fork_session(thread.session_id, checkpoint_id)
