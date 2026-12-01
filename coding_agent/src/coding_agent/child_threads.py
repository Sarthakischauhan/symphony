"""What a client may do with each subagent: the agent decides, clients render it.

The TUI, stdio and web clients ask the agent rather than working out a child's
state from events. A child takes a user reply only while it runs; a finished
child is forked into a new conversation instead of being restarted.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from core_ai.types import Content
from core_harness import CoreHarness, UserInput
from core_harness.addons.subagent.background import ChildTask

from coding_agent.addons.persistence import JsonlPersistence


@dataclass(frozen=True)
class ChildThread:
    """One subagent of the current session and the actions it allows."""

    child_id: str
    session_id: str
    label: str
    status: str
    can_reply: bool
    can_fork: bool


class ChildFinished(RuntimeError):
    """A user reply was sent to a child that is no longer running."""


class ChildRunning(RuntimeError):
    """A fork was asked for while the child is still running."""


class UnknownChild(LookupError):
    """No child with this id belongs to the agent's current session."""


class ChildThreads:
    """Subagent queries and user actions, mixed into ``CodingAgent``.

    Children started in this process are read from ``harness.child_tasks``:
    a child is running while its task is not done. Children of a resumed
    session come from the session store; one that was running when its
    process ended reads ``interrupted``. Either way ``can_fork`` comes from
    the store's fork checkpoints, the same ones ``fork_session`` uses.
    """

    harness: CoreHarness
    session_id: str
    session_store: Optional[JsonlPersistence]

    def _live_child(self, child_id: str) -> Optional[ChildTask]:
        record = self.harness.child_tasks.get(child_id)
        # Background bash jobs share child_tasks but have no child identity.
        if record is None or record.identity is None or record.identity.parent_session_id != self.session_id:
            return None
        return record

    async def _stored_children(self) -> dict[str, dict[str, Any]]:
        store = self.session_store
        if store is None:
            return {}
        stored = await store.load_children(parent_session_id=self.session_id)
        return {str(item["child_id"]): item for item in stored}

    async def _has_completed_turn(self, session_id: str) -> bool:
        store = self.session_store
        if store is None:
            return False
        try:
            return bool(await store.list_fork_checkpoints(session_id))
        except ValueError:
            # No journal for the child yet, or a session that cannot be resumed.
            return False

    async def _thread(self, child_id: str, live: Optional[ChildTask],
                      stored: Optional[dict[str, Any]]) -> ChildThread:
        if live is not None:
            running = live.task is not None and not live.task.done()
            status = "running" if running else live.status
            session_id, label = live.session_id, live.label
        else:
            assert stored is not None
            running = False
            status = str(stored.get("status") or "")
            status = "interrupted" if status == "running" else status
            session_id = str(stored.get("child_session_id") or child_id)
            label = str(stored.get("label") or "")
        return ChildThread(
            child_id=child_id, session_id=session_id, label=label, status=status, can_reply=running,
            can_fork=not running and await self._has_completed_turn(session_id),
        )

    async def child_threads(self) -> list[ChildThread]:
        """Every child of the current session, in spawn order."""
        stored = await self._stored_children()
        live = [child_id for child_id in self.harness.child_tasks
                if child_id not in stored and self._live_child(child_id) is not None]
        return [await self._thread(child_id, self._live_child(child_id), stored.get(child_id))
                for child_id in [*stored, *live]]

    async def child_thread(self, child_id: str) -> ChildThread:
        """One child of the current session. Raises ``UnknownChild``."""
        live = self._live_child(child_id)
        stored = None
        if live is None:
            stored = (await self._stored_children()).get(child_id)
            if stored is None:
                raise UnknownChild(f"No subagent {child_id} in this conversation.")
        return await self._thread(child_id, live, stored)

    async def message_child(self, child_id: str, message: Content) -> None:
        """Send a user reply into a running child's current run.

        A finished child is never restarted (only the model's ``message_agent``
        may continue one): ``ChildFinished`` tells the client to fork it
        instead. Raises ``UnknownChild`` for an id outside this session.
        """
        if not message:
            raise ValueError("message cannot be empty")
        live = self._live_child(child_id)
        if live is None:
            await self.child_thread(child_id)  # UnknownChild unless it is a stored child
        if (live is None or live.task is None or live.task.done()
                or not live.child.submit(UserInput(message))):
            raise ChildFinished("Subagent has finished; fork it to continue.")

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
