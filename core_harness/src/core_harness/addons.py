from __future__ import annotations

from typing import Any, Optional

from core_harness.compaction import Compactor, KeepSystemRecentCompactor
from core_harness.heap import ContextHeap
from core_harness.types import HarnessConfig

HOOKS = ("before_run", "before_turn", "before_tool", "after_turn", "after_run", "on_tool", "on_compact")


class Addon:
    name: str = ""

    def attach(self, harness: Any) -> None: ...

    def fork_for_child(self, parent_harness: Any) -> Optional["Addon"]:
        return None

    async def before_run(self, **payload: Any) -> None: ...

    async def before_turn(self, **payload: Any) -> None: ...

    async def before_tool(self, **payload: Any) -> Optional[str]: ...

    async def after_turn(self, **payload: Any) -> None: ...

    async def after_run(self, **payload: Any) -> None: ...

    async def on_tool(self, **payload: Any) -> None: ...

    async def on_compact(self, **payload: Any) -> None: ...


class CompactionAddon(Addon):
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


class ContextHeapAddon(Addon):
    name = "context_heap"

    def __init__(self, heap: Optional[ContextHeap] = None) -> None:
        self.heap = heap if heap is not None else ContextHeap()

    def attach(self, harness: Any) -> None:
        harness.state.heap = self.heap
        harness.state.heap_scope = str(harness.agent_id)

    def fork_for_child(self, parent_harness: Any) -> "ContextHeapAddon":
        return ContextHeapAddon(self.heap)


def compaction_from_config(config: HarnessConfig) -> CompactionAddon:
    return CompactionAddon(keep_recent_tools=config.compaction_keep_recent_tools,
                           target_tokens=config.context_target_tokens)
