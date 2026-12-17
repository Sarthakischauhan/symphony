"""Harness add-ons for durable learning and explicit memory retrieval."""

from __future__ import annotations

import logging
import re
import sqlite3
from typing import Any, Callable, Optional

from core_ai.content import text_from_content
from core_ai.types import Message
from core_harness import Addon

from coding_agent.addons.learning.loop import LearningLoop
from coding_agent.addons.learning.store import MEMORY_CONTEXT_PREFIX, LearningStore


logger = logging.getLogger(__name__)

LEARNING_IDLE_DELAY_SECONDS = 0.0

_MEMORY_BLOCK = re.compile(
    r"\n*" + re.escape(MEMORY_CONTEXT_PREFIX) + r"(?:\n[^\n]+)*"
)


def strip_memory_context(content: str) -> str:
    """Remove labeled memory blocks from text (older builds wrote them into system)."""
    return _MEMORY_BLOCK.sub("", content).rstrip()


def capture_memory(loop: LearningLoop, task: str, messages: list[Any]) -> None:
    """Memory I/O must never turn a successful agent turn into a failure."""
    try:
        loop.capture(task, messages)
    except (OSError, UnicodeError, ValueError, sqlite3.Error):
        logger.warning("Memory capture unavailable; agent turn continues", exc_info=True)


class LearningAddon(Addon):
    """Durably capture each turn without rewriting inference history.

    Capture input is persisted before background extraction. New user messages
    never discard pending jobs. Children bind their own capture loop.
    """

    name = "learning"

    def __init__(
        self,
        loop: LearningLoop,
        *,
        should_review: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.loop = loop
        self.should_review = should_review or (lambda: True)

    def attach(self, harness: Any) -> None:
        """Capture notices (bad extraction output) go to this harness's control plane."""
        self.loop.emit = harness.emit

    def fork_for_child(self, parent_harness: Any) -> None:
        """Skip inherit: child runs do not observe or record learning."""
        del parent_harness
        return None

    async def before_run(self, **payload: Any) -> None:
        self.task = next((text_from_content(m.content) for m in reversed(payload.get("messages") or [])
                          if isinstance(m, Message) and m.role == "user"), str(payload.get("task") or ""))
        self.loop.begin_run()

    async def after_turn(self, **payload: Any) -> None:
        if self.should_review():
            capture_memory(self.loop, getattr(self, "task", ""), payload.get("messages") or [])

    async def after_run(self, **payload: Any) -> None:
        if self.should_review() and payload.get("result") is not None:
            capture_memory(self.loop, getattr(self, "task", ""), payload["result"].messages)

    async def on_compact(self, **payload: Any) -> None:
        if self.should_review() and payload.get("messages"):
            capture_memory(self.loop, getattr(self, "task", ""), payload["messages"])


class SessionMemoryAddon(Addon):
    """Bind child-local memory tools without inheriting parent reflection tasks."""

    name = "session_memory"

    def __init__(
        self, store_factory: Callable[[str], LearningStore], *,
        learning_enabled: bool = True,
    ) -> None:
        self.store_factory = store_factory
        self.learning_enabled = learning_enabled

    def attach(self, harness: Any) -> None:
        from coding_agent.tools.memory import MemoryGetTool, MemorySearchTool, MemoryTool

        self.store = self.store_factory(harness.session_id)
        self.loop = LearningLoop(self.store, registry=harness.registry, model_id=harness.model_id)
        # The harness normally shares tool objects with its parent. Replace only
        # memory so concurrent children cannot rebind the parent's store.
        for name, tool in list(harness.tools.items()):
            if isinstance(tool, (MemoryTool, MemorySearchTool, MemoryGetTool)):
                harness.tools[name] = type(tool)(tool.workspace, store=self.store)

    async def before_run(self, **payload: Any) -> None:
        self.task = next((text_from_content(m.content) for m in reversed(payload.get("messages") or [])
                          if isinstance(m, Message) and m.role == "user"), str(payload.get("task") or ""))
        if self.learning_enabled:
            self.loop.begin_run()

    async def after_turn(self, **payload: Any) -> None:
        if self.learning_enabled:
            capture_memory(self.loop, getattr(self, "task", ""), payload.get("messages") or [])
