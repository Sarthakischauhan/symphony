from __future__ import annotations

from typing import Any, Callable, Optional

from core_harness.compaction import Compactor, KeepSystemRecentCompactor
from core_harness.summary_compaction import SUMMARY_PROMPT, InferenceCompactor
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
    """Summarize older turns with the model, or delegate to a supplied compactor.

    ``history`` maps a session id to where its full message log is, such as a file
    path, so a summary can say where to look up what it leaves out.

    ``model_id``, ``max_output_tokens``, ``max_transcript_chars`` and ``system_prompt``
    configure a separate summary request. Setting any of them uses it instead of
    asking the run's own model from its cached context.
    """

    name = "compaction"

    def __init__(self, compactor: Compactor | None = None, *, keep_recent_tools: int = 32,
                 target_tokens: Optional[int] = None, prompt: str = SUMMARY_PROMPT,
                 history: Optional[Callable[[str], str]] = None, model_id: Optional[str] = None,
                 max_output_tokens: Optional[int] = None, max_transcript_chars: Optional[int] = None,
                 system_prompt: Optional[str] = None) -> None:
        if isinstance(compactor, KeepSystemRecentCompactor):
            keep_recent_tools, target_tokens = compactor.keep_recent_tools, compactor.target_tokens
        self.compactor = compactor
        self._supplied = compactor
        self.keep_recent_tools, self.target_tokens = keep_recent_tools, target_tokens
        self.prompt = prompt
        self.history = history
        given = {"model_id": model_id, "max_output_tokens": max_output_tokens,
                 "max_transcript_chars": max_transcript_chars, "system_prompt": system_prompt}
        self.separate = {name: value for name, value in given.items() if value is not None}
        if self.separate and prompt != SUMMARY_PROMPT:
            raise ValueError("prompt is for the cached summary; use system_prompt with the separate request options")

    def attach(self, harness: Any) -> None:
        history = self.history
        locate = None if history is None else lambda: history(harness.current_session_id)
        source = {"registry": harness.registry, "model_id": lambda: str(harness.model_id),
                  **self.separate} if self.separate else {"ask": harness.ask}
        self.compactor = self._supplied or InferenceCompactor(
            **source, keep_recent_tools=self.keep_recent_tools, target_tokens=self.target_tokens,
            prompt=self.prompt, footer=lambda: _footer(harness, locate))
        harness.state.compactor = self.compactor

    def fork_for_child(self, parent_harness: Any) -> "CompactionAddon":
        supplied = self._supplied
        if isinstance(supplied, KeepSystemRecentCompactor):
            supplied = KeepSystemRecentCompactor(supplied.keep_recent_tools, supplied.target_tokens)
        return CompactionAddon(supplied, keep_recent_tools=self.keep_recent_tools, target_tokens=self.target_tokens,
                               prompt=self.prompt, history=self.history, **self.separate)


def _footer(harness: Any, locate: Optional[Callable[[], str]]) -> str:
    running = [f"{record.label or 'subagent'} ({record.child_id})" for record in harness.child_tasks.values()
               if record.task is not None and not record.task.done()]
    lines = [f"Still running, do not start again: {', '.join(running)}."] if running else []
    if locate is not None:
        lines.append(f"Full history, one JSON message per line: {locate()}")
    return "\n".join(lines)


def compaction_from_config(config: HarnessConfig) -> CompactionAddon:
    return CompactionAddon(keep_recent_tools=config.compaction_keep_recent_tools,
                           target_tokens=config.context_target_tokens)
