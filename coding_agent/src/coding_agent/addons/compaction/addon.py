"""Harness add-on that mounts ``InferenceCompactor``."""

from __future__ import annotations

from typing import Any, Optional

from coding_agent.addons.compaction.compactor import (
    DEFAULT_SUMMARY_MAX_OUTPUT_TOKENS,
    InferenceCompactor,
)
from coding_agent.addons.compaction.transcript import DEFAULT_TRANSCRIPT_MAX_CHARS
from coding_agent.config.config import CompactionConfig
from core_harness import Addon, HarnessConfig


class AiCompactionAddon(Addon):

    name = "compaction"

    def __init__(
        self,
        *,
        keep_recent_tools: int = 32,
        target_tokens: Optional[int] = None,
        max_output_tokens: int = DEFAULT_SUMMARY_MAX_OUTPUT_TOKENS,
        max_transcript_chars: int = DEFAULT_TRANSCRIPT_MAX_CHARS,
        model_id: Optional[str] = None,
    ) -> None:
        self.keep_recent_tools = keep_recent_tools
        self.target_tokens = target_tokens
        self.max_output_tokens = max_output_tokens
        self.max_transcript_chars = max_transcript_chars
        self.model_id = model_id
        self.compactor: Optional[InferenceCompactor] = None

    def attach(self, harness: Any) -> None:
        self.compactor = InferenceCompactor(
            registry=harness.registry,
            model_id=self.model_id or (lambda: str(harness.model_id)),
            keep_recent_tools=self.keep_recent_tools,
            target_tokens=self.target_tokens,
            max_output_tokens=self.max_output_tokens,
            max_transcript_chars=self.max_transcript_chars,
        )
        harness.state.compactor = self.compactor

    def fork_for_child(self, parent_harness: Any) -> AiCompactionAddon:
        del parent_harness
        return AiCompactionAddon(
            keep_recent_tools=self.keep_recent_tools,
            target_tokens=self.target_tokens,
            max_output_tokens=self.max_output_tokens,
            max_transcript_chars=self.max_transcript_chars,
            model_id=self.model_id,
        )


def ai_compaction_from_config(
    harness_config: HarnessConfig,
    compaction: CompactionConfig,
) -> AiCompactionAddon:
    return AiCompactionAddon(
        keep_recent_tools=harness_config.compaction_keep_recent_tools,
        target_tokens=harness_config.context_target_tokens,
        max_output_tokens=compaction.max_output_tokens,
        max_transcript_chars=compaction.max_transcript_chars,
    )


__all__ = ["AiCompactionAddon", "ai_compaction_from_config"]
