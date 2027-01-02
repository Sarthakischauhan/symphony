"""The harness add-ons every Symphony agent, parent or child, is built from."""

from __future__ import annotations

from typing import Any, Callable, Optional

from coding_agent.addons.learning.addon import LearningAddon
from coding_agent.addons.learning.loop import LearningLoop
from coding_agent.addons.persistence.protocol import as_local_store
from core_harness import CompactionAddon, HarnessConfig, Persistence, PersistenceAddon, SubagentAddon


def default_addons(
    *,
    persistence: Persistence,
    harness_config: HarnessConfig,
    spawn_configure: Any = None,
    include_subagent: bool = True,
    learning: Optional[LearningLoop] = None,
    should_review: Optional[Callable[[], bool]] = None,
) -> list:
    local = as_local_store(persistence)
    history = local.history_path if local is not None else None
    addons: list = [
        PersistenceAddon(persistence),
        CompactionAddon(
            keep_recent_tools=harness_config.compaction_keep_recent_tools,
            target_tokens=harness_config.context_target_tokens,
            history=history,
        ),
    ]
    if include_subagent:
        addons.append(SubagentAddon(configure=spawn_configure, background=True, exclude_tools=("spawn_agent", "message_agent", "browser")))
    if learning is not None:
        addons.append(LearningAddon(learning, should_review=should_review))
    return addons


__all__ = ["default_addons"]
