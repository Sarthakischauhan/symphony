from __future__ import annotations

from typing import Any, Optional

from core_harness.compaction import Compactor, KeepSystemRecentCompactor
from core_harness.summary_compaction import (
    DEFAULT_SUMMARY_MAX_OUTPUT_TOKENS,
    DEFAULT_SUMMARY_SYSTEM_PROMPT,
    DEFAULT_TRANSCRIPT_MAX_CHARS,
    InferenceCompactor,
)
from core_harness.types import HarnessConfig, ToolResult

HOOKS = ("prepare", "before_run", "check_input", "before_turn", "before_model", "before_tool", "after_tool", "after_turn",
         "check_output", "after_run", "on_tool", "on_compact")


class Addon:
    name: str = ""

    def attach(self, harness: Any) -> None: ...

    def fork_for_child(self, parent_harness: Any) -> Optional["Addon"]:
        return None

    async def prepare(self, **payload: Any) -> None:
        """Register anything the run's tool list depends on."""

    async def aclose(self) -> None:
        """Release what the add-on holds; called by ``CoreHarness.aclose``."""

    async def before_run(self, **payload: Any) -> None: ...

    async def check_input(self, **payload: Any) -> Optional[str]:
        """Return a reason to reject user ``content`` before the model sees it."""

    async def before_turn(self, **payload: Any) -> None: ...

    async def before_model(self, **payload: Any) -> None:
        """Edit ``messages``, the list about to be sent. History is not changed."""

    async def before_tool(self, **payload: Any) -> Optional[str]:
        """Return a reason to deny the call. Changes to ``arguments`` reach the tool."""

    async def after_tool(self, **payload: Any) -> Optional[ToolResult]:
        """Return a replacement for ``result``, or a string to replace only its content."""

    async def check_output(self, **payload: Any) -> Optional[str]:
        """Return a reason to reject the final ``output_text``."""

    async def after_turn(self, **payload: Any) -> None: ...

    async def after_run(self, **payload: Any) -> None: ...

    async def on_tool(self, **payload: Any) -> None: ...

    async def on_compact(self, **payload: Any) -> None: ...


class CompactionAddon(Addon):
    """Summarize older turns with the model, or delegate to a supplied compactor."""

    name = "compaction"

    def __init__(self, compactor: Compactor | None = None, *, keep_recent_tools: int = 32,
                 target_tokens: Optional[int] = None, model_id: Optional[str] = None,
                 max_output_tokens: int = DEFAULT_SUMMARY_MAX_OUTPUT_TOKENS,
                 max_transcript_chars: int = DEFAULT_TRANSCRIPT_MAX_CHARS,
                 system_prompt: str = DEFAULT_SUMMARY_SYSTEM_PROMPT) -> None:
        if isinstance(compactor, KeepSystemRecentCompactor):
            keep_recent_tools, target_tokens = compactor.keep_recent_tools, compactor.target_tokens
        self.compactor = compactor
        self._supplied = compactor
        self.keep_recent_tools, self.target_tokens = keep_recent_tools, target_tokens
        self.model_id = model_id
        self.max_output_tokens = max_output_tokens
        self.max_transcript_chars = max_transcript_chars
        self.system_prompt = system_prompt

    def attach(self, harness: Any) -> None:
        self.compactor = self._supplied or InferenceCompactor(
            registry=harness.registry, model_id=self.model_id or (lambda: str(harness.model_id)),
            keep_recent_tools=self.keep_recent_tools, target_tokens=self.target_tokens,
            max_output_tokens=self.max_output_tokens, max_transcript_chars=self.max_transcript_chars,
            system_prompt=self.system_prompt)
        harness.state.compactor = self.compactor

    def fork_for_child(self, parent_harness: Any) -> "CompactionAddon":
        supplied = self._supplied
        if isinstance(supplied, KeepSystemRecentCompactor):
            supplied = KeepSystemRecentCompactor(supplied.keep_recent_tools, supplied.target_tokens)
        return CompactionAddon(
            supplied, keep_recent_tools=self.keep_recent_tools, target_tokens=self.target_tokens,
            model_id=self.model_id, max_output_tokens=self.max_output_tokens,
            max_transcript_chars=self.max_transcript_chars, system_prompt=self.system_prompt)


def compaction_from_config(config: HarnessConfig) -> CompactionAddon:
    return CompactionAddon(keep_recent_tools=config.compaction_keep_recent_tools,
                           target_tokens=config.context_target_tokens)
