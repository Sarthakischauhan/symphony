"""Harness add-ons for durable learning and explicit memory retrieval."""

from __future__ import annotations

import logging
import re
import sqlite3
from typing import Any, Callable, Optional

from core_ai.content import text_from_content
from core_ai.types import Message
from core_harness.context import is_turn_context

from coding_agent.addons.learning.loop import LearningLoop
from coding_agent.addons.learning.store import MEMORY_CONTEXT_PREFIX, LearningStore
from core_harness import Addon

logger = logging.getLogger(__name__)

LEARNING_IDLE_DELAY_SECONDS = 0.0

_MEMORY_BLOCK = re.compile(
    r"\n*" + re.escape(MEMORY_CONTEXT_PREFIX) + r"(?:\n[^\n]+)*"
)


def strip_memory_context(content: str) -> str:
    return _MEMORY_BLOCK.sub("", content).rstrip()


def capture_memory(loop: LearningLoop, task: str, messages: list[Any]) -> None:
    try:
        loop.capture(task, messages)
    except (OSError, UnicodeError, ValueError, sqlite3.Error):
        logger.warning("Memory capture unavailable; agent turn continues", exc_info=True)


class LearningAddon(Addon):

    name = "learning"

    def __init__(
        self,
        loop: LearningLoop,
        *,
        should_review: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.loop = loop
        self.should_review = should_review or (lambda: True)
        self.task = ""

    def attach(self, harness: Any) -> None:
        self.loop.emit = harness.emit

    def fork_for_child(self, parent_harness: Any) -> None:
        del parent_harness
        return None

    async def before_run(self, **payload: Any) -> None:
        self.task = next((text_from_content(m.content) for m in reversed(payload.get("messages") or [])
                          if isinstance(m, Message) and m.role == "user" and not is_turn_context(m)), str(payload.get("task") or ""))
        self.loop.begin_run()

    async def after_turn(self, **payload: Any) -> None:
        if self.should_review():
            capture_memory(self.loop, self.task, payload.get("messages") or [])

    async def after_run(self, **payload: Any) -> None:
        if self.should_review() and payload.get("result") is not None:
            capture_memory(self.loop, self.task, payload["result"].messages)

    async def on_compact(self, **payload: Any) -> None:
        if self.should_review() and payload.get("messages"):
            capture_memory(self.loop, self.task, payload["messages"])

    async def aclose(self) -> None:
        await self.loop.shutdown()


class SessionMemoryAddon(Addon):

    name = "session_memory"

    def __init__(
        self, store_factory: Callable[[str], LearningStore], *,
        learning_enabled: bool = True,
    ) -> None:
        self.store_factory = store_factory
        self.learning_enabled = learning_enabled
        self.task = ""
        self.loop: Optional[LearningLoop] = None

    def attach(self, harness: Any) -> None:
        from coding_agent.tools.memory import MemoryGetTool, MemorySearchTool, MemoryTool

        self.store = self.store_factory(harness.session_id)
        self.loop = LearningLoop(self.store, registry=harness.registry, model_id=harness.model_id)
        for name, tool in list(harness.tools.items()):
            if isinstance(tool, (MemoryTool, MemorySearchTool, MemoryGetTool)):
                harness.tools[name] = type(tool)(tool.workspace, store=self.store)

    async def before_run(self, **payload: Any) -> None:
        self.task = next((text_from_content(m.content) for m in reversed(payload.get("messages") or [])
                          if isinstance(m, Message) and m.role == "user" and not is_turn_context(m)), str(payload.get("task") or ""))
        if self.learning_enabled:
            self.loop.begin_run()

    async def after_turn(self, **payload: Any) -> None:
        if self.learning_enabled and self.loop is not None:
            capture_memory(self.loop, self.task, payload.get("messages") or [])

    async def aclose(self) -> None:
        if self.loop is not None:
            await self.loop.shutdown()
