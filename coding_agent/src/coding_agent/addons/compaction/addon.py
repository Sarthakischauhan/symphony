"""Configure the harness compaction add-on for the coding agent."""

from __future__ import annotations

from coding_agent.addons.compaction.prompts import COMPACTION_SYSTEM_PROMPT
from coding_agent.config.config import CompactionConfig
from core_harness import CompactionAddon, HarnessConfig


def ai_compaction_from_config(
    harness_config: HarnessConfig,
    compaction: CompactionConfig,
) -> CompactionAddon:
    return CompactionAddon(
        keep_recent_tools=harness_config.compaction_keep_recent_tools,
        target_tokens=harness_config.context_target_tokens,
        max_output_tokens=compaction.max_output_tokens,
        max_transcript_chars=compaction.max_transcript_chars,
        system_prompt=COMPACTION_SYSTEM_PROMPT,
    )


__all__ = ["ai_compaction_from_config"]
