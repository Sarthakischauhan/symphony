from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass
from typing import Any, Callable, Literal, Optional, Sequence, Union

from core_harness.compaction import Compactor, KeepSystemRecentCompactor
from core_harness.summary_compaction import SUMMARY_PROMPT, InferenceCompactor
from core_harness.types import HarnessConfig, ToolResult

logger = logging.getLogger(__name__)

HOOKS = ("prepare", "before_run", "check_input", "before_turn", "before_model", "before_tool", "after_tool", "after_turn",
         "check_output", "after_run", "on_tool", "on_compact")
VETO_HOOKS = frozenset({"before_tool", "check_input", "check_output"})

HookHandler = Callable[..., Any]
PromptProvider = Union[str, Callable[[], str]]
CloseHandler = Callable[[], Any]
ChildPolicy = Literal["none", "share"]
HookErrorCallback = Callable[[str, str, Exception], None]


@dataclass(eq=False)
class HookRegistration:
    hook: str
    handler: HookHandler
    priority: int = 0
    fail_closed: bool = False
    active: bool = True

    def cancel(self) -> None:
        self.active = False


@dataclass(eq=False)
class PromptRegistration:
    provider: PromptProvider
    active: bool = True

    def cancel(self) -> None:
        self.active = False


@dataclass(eq=False)
class CloseRegistration:
    handler: CloseHandler
    active: bool = True

    def cancel(self) -> None:
        self.active = False


class Addon:
    name: str = ""
    priority: int = 0
    fail_closed: bool = True

    def attach(self, harness: Any) -> None: ...

    def detach(self, harness: Any) -> None: ...

    def prompt_sections(self, harness: Any) -> Sequence[str]:
        del harness
        return ()

    def on_hook_error(self, hook: str, error: Exception) -> None:
        del hook, error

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


class ExtensionAddon(Addon):
    """Bridge declarative hook, prompt, and cleanup registrations into CoreHarness."""

    fail_closed = False

    def __init__(
        self,
        name: str,
        *,
        hooks: Sequence[HookRegistration] = (),
        prompts: Sequence[PromptRegistration] = (),
        closers: Sequence[CloseRegistration] = (),
        child_policy: ChildPolicy = "none",
        priority: int = 0,
        on_failure: Optional[HookErrorCallback] = None,
    ) -> None:
        self.name = name
        self.priority = priority
        self.child_policy = child_policy
        self.on_failure = on_failure
        self._hooks: dict[str, tuple[HookRegistration, ...]] = {}
        by_hook: dict[str, list[HookRegistration]] = {}
        for item in hooks:
            if item.hook not in HOOKS:
                raise ValueError(f"unknown addon hook: {item.hook!r}")
            by_hook.setdefault(item.hook, []).append(item)
        for hook_name, items in by_hook.items():
            self._hooks[hook_name] = tuple(sorted(items, key=lambda item: item.priority))
        self._prompts = tuple(prompts)
        self._closers = tuple(closers)
        self._closed = False

    def fork_for_child(self, parent_harness: Any) -> Optional["ExtensionAddon"]:
        del parent_harness
        if self.child_policy != "share":
            return None
        all_hooks = tuple(item for items in self._hooks.values() for item in items)
        return ExtensionAddon(
            self.name,
            hooks=all_hooks,
            prompts=self._prompts,
            closers=(),
            child_policy=self.child_policy,
            priority=self.priority,
            on_failure=self.on_failure,
        )

    def prompt_sections(self, harness: Any) -> Sequence[str]:
        del harness
        sections: list[str] = []
        for item in self._prompts:
            if not item.active:
                continue
            try:
                text = item.provider() if callable(item.provider) else item.provider
            except Exception as exc:
                logger.warning("addon %s prompt provider failed", self.name, exc_info=True)
                if self.on_failure is not None:
                    self.on_failure(self.name, "prompt", exc)
                continue
            if isinstance(text, str) and text.strip():
                sections.append(text.strip())
        return tuple(sections)

    async def _run_hook(self, hook: str, payload: dict[str, Any]) -> Any:
        replaced = None
        for item in self._hooks.get(hook, ()):
            if not item.active:
                continue
            try:
                outcome = item.handler(**payload)
                if inspect.isawaitable(outcome):
                    outcome = await outcome
            except Exception as exc:
                if item.fail_closed:
                    raise
                logger.warning("addon %s lifecycle hook %s failed", self.name, hook, exc_info=True)
                if self.on_failure is not None:
                    self.on_failure(self.name, hook, exc)
                continue
            if hook in VETO_HOOKS and outcome:
                return outcome
            if hook == "after_tool" and outcome is not None:
                if isinstance(outcome, str):
                    outcome = payload["result"].model_copy(update={"content": outcome})
                replaced = payload["result"] = outcome
        return replaced

    async def prepare(self, **payload: Any) -> None:
        await self._run_hook("prepare", payload)

    async def before_run(self, **payload: Any) -> None:
        await self._run_hook("before_run", payload)

    async def check_input(self, **payload: Any) -> Optional[str]:
        return await self._run_hook("check_input", payload)

    async def before_turn(self, **payload: Any) -> None:
        await self._run_hook("before_turn", payload)

    async def before_model(self, **payload: Any) -> None:
        await self._run_hook("before_model", payload)

    async def before_tool(self, **payload: Any) -> Optional[str]:
        return await self._run_hook("before_tool", payload)

    async def after_tool(self, **payload: Any) -> Optional[ToolResult]:
        return await self._run_hook("after_tool", payload)

    async def check_output(self, **payload: Any) -> Optional[str]:
        return await self._run_hook("check_output", payload)

    async def after_turn(self, **payload: Any) -> None:
        await self._run_hook("after_turn", payload)

    async def after_run(self, **payload: Any) -> None:
        await self._run_hook("after_run", payload)

    async def on_tool(self, **payload: Any) -> None:
        await self._run_hook("on_tool", payload)

    async def on_compact(self, **payload: Any) -> None:
        await self._run_hook("on_compact", payload)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        for item in self._closers:
            if not item.active:
                continue
            item.cancel()
            try:
                outcome = item.handler()
                if inspect.isawaitable(outcome):
                    await outcome
            except Exception as exc:
                logger.warning("addon %s close handler failed", self.name, exc_info=True)
                if self.on_failure is not None:
                    self.on_failure(self.name, "dispose", exc)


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
