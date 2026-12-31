"""Configure the harness compaction add-on for the coding agent."""

from __future__ import annotations

from typing import Callable, Optional

from core_harness import CompactionAddon, HarnessConfig


def ai_compaction_from_config(
    harness_config: HarnessConfig,
    history: Optional[Callable[[str], str]] = None,
) -> CompactionAddon:
    return CompactionAddon(
        keep_recent_tools=harness_config.compaction_keep_recent_tools,
        target_tokens=harness_config.context_target_tokens,
        history=history,
    )


__all__ = ["ai_compaction_from_config"]
