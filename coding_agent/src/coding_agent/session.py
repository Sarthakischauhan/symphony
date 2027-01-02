from __future__ import annotations

import asyncio
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, List, Optional

from core_ai.content import text_from_content
from core_ai.registry import ModelRegistry
from core_ai.types import Content, Message
from core_harness.mcp_client.manager import McpManager
from core_harness.mcp_client.subscriptions import EventSubscriptions

from coding_agent.addons.approvals import ApprovalAddon
from coding_agent.addons.inbox.sqlite import SqliteInboxStore
from coding_agent.addons.learning.addon import SessionMemoryAddon
from coding_agent.addons.learning.loop import LearningLoop
from coding_agent.addons.learning.store import LearningStore
from coding_agent.addons.manager.runtime import UserAddonRuntime
from coding_agent.addons.persistence.protocol import LocalSessionStore, as_local_store
from coding_agent.addons.plugins.resolve import PluginSet, ToolOrigin
from coding_agent.addons.recap import TurnRecap
from coding_agent.addons.skills.discovery import SkillSet
from coding_agent.addons.title import SessionTitle
from coding_agent.config.agent_profiles import load_agent_profile
from coding_agent.config.config import CodingAgentConfig
from coding_agent.config.personalities import compose_system_prompt
from coding_agent.config.prompts import CODEMODE_GUIDANCE
from coding_agent.modules import AgentModule
from coding_agent.tools.bash_jobs import BashJobs
from coding_agent.tools.codemode import CodeModeScope
from coding_agent.tools.memory import MemoryGetTool, MemorySearchTool, MemoryTool
from core_harness import (
    ChildConfig,
    ContextReport,
    ControlPlaneEventType,
    CoreHarness,
    EventSink,
    ExtensionAddon,
    HarnessResult,
    Persistence,
    Tool,
    build_context_report,
    estimate_prompt_tokens,
)

_PROJECT_INSTRUCTION_BYTES = 8_000
logger = logging.getLogger(__name__)


@lru_cache(maxsize=32)
def _read_project_instructions(path_str: str, mtime_ns: int, size: int) -> str:
    del mtime_ns, size
    try:
        text = Path(path_str).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""
    text = text.replace("\x00", "").strip()
    if not text:
        return ""
    return (
        "Project instructions (from AGENTS.md; the user's request outranks them):\n"
        + text
    )


def _project_instructions(workspace: Path) -> str:
    path = Path(workspace) / "AGENTS.md"
    if path.is_symlink() or not path.is_file():
        return ""
    try:
        stat = path.stat()
    except OSError:
        return ""
    if stat.st_size > _PROJECT_INSTRUCTION_BYTES:
        return ""
    return _read_project_instructions(str(path), stat.st_mtime_ns, stat.st_size)


class SessionRuntime:

    workspace: Path
    config: CodingAgentConfig
    sink: EventSink
    registry: ModelRegistry
    model_id: str
    session_id: str
    persistence: Persistence
    goal: str
    base_system_prompt: str
    learning_store: LearningStore
    learning_loop: Optional[LearningLoop]
    plugins: PluginSet
    skills: SkillSet
    bash_jobs: BashJobs
    tools: List[Tool]
    approval: ApprovalAddon
    inbox_store: Optional[SqliteInboxStore]
    harness: CoreHarness
    user_addons: UserAddonRuntime
    mcp: McpManager
    subscriptions: EventSubscriptions
    turn_recap: TurnRecap
    session_title: SessionTitle
    _active_runs: int
    _modules: tuple[AgentModule, ...]

    def _unmount_user_addons(self) -> None:
        raise NotImplementedError

    def _unsubscribe_addons(self) -> None:
        raise NotImplementedError

    def tool_origins(self) -> dict[str, ToolOrigin]:
        raise NotImplementedError

    def start_mcp(self) -> None:
        raise NotImplementedError

    def reload_user_addons(self) -> str:
        raise NotImplementedError

    def _spawn_child_config(
        self,
        *,
        prompt: str = "",
        label: str = "",
        model_id: Optional[str] = None,
        max_turns: Optional[int] = None,
        profile: str = "",
        **_: Any,
    ) -> ChildConfig:
        del prompt, label
        turns = max(1, int(max_turns)) if max_turns else None
        child_profile = load_agent_profile(self.workspace, profile) if profile else None
        requested = str(model_id or (child_profile.model if child_profile else "")).strip()
        mid = requested or None
        selected_provider = (mid or self.model_id).partition(":")[0]
        namespaces = self.registry.namespaces() if isinstance(self.registry, ModelRegistry) else ()
        if namespaces and selected_provider not in namespaces:
            raise ValueError(f"Child provider {selected_provider!r} is not configured; no fallback was used.")
        allowed = None
        if child_profile and (child_profile.tools, child_profile.plugins) != (None, None):
            available = [name for name in self.harness.tools if name not in {"spawn_agent", "message_agent", "browser"}]
            unavailable = set(child_profile.tools or ()) - set(available)
            if unavailable:
                raise ValueError(f"child profile requests unavailable tools: {', '.join(sorted(unavailable))}")
            self.plugins.require(child_profile.plugins or ())
            origins = self.tool_origins()
            allowed = tuple(name for name in available if child_profile.allows(name, origins.get(name, ToolOrigin()).plugin))
        prompt = self.config.harness.subagent_system_prompt
        if "codemode" in self.harness.tools and (allowed is None or "codemode" in allowed):
            prompt += "\n\n" + CODEMODE_GUIDANCE
        if child_profile and child_profile.instructions:
            prompt += "\n\n" + child_profile.instructions
        return ChildConfig(
            model_id=mid or None,
            system_prompt=prompt,
            tool_names=allowed,
            max_turns=turns,
            sink=self.sink,
            addon_factory=self._child_addons,
        )

    @property
    def session_store(self) -> Optional[LocalSessionStore]:
        return as_local_store(self.persistence)

    def _session_dir(self, session_id: str) -> Optional[Path]:
        store = self.session_store
        return store.session_dir(session_id) if store is not None else None

    def session_costs(self, session_id: str) -> dict[str, float]:
        store = self.session_store
        return store.session_costs(session_id) if store is not None else {}

    def bind_session(self, session_id: str) -> None:
        self.turn_recap.cancel()
        self.session_title.cancel()
        self.session_id = session_id
        self.harness.session_id = session_id
        self.subscriptions.bind(session_id)
        self.learning_store.bind_session(session_id, self._session_dir(session_id))

    def _child_addons(self, parent: CoreHarness) -> list:
        from coding_agent.agent import default_addons

        addons = default_addons(
            persistence=self.persistence,
            harness_config=parent.config,
            include_subagent=False,
        )
        addons.append(
            SessionMemoryAddon(
                lambda session_id: LearningStore(
                    self.workspace,
                    max_lessons=self.config.learning.max_lessons,
                    session_dir=self._session_dir(session_id),
                ),
                learning_enabled=self.config.learning.enabled,
            )
        )
        addons.append(CodeModeScope(self.tool_origins()))
        for addon in parent.addons:
            if isinstance(addon, ExtensionAddon):
                forked = addon.fork_for_child(parent)
                if forked is not None:
                    addons.append(forked)
        gate = self.approval.fork_for_child(parent)
        return addons + ([gate] if gate is not None else [])

    async def run(
        self,
        user_input: Optional[Content] = None,
        *,
        conversation: Optional[List[Message]] = None,
        session_id: Optional[str] = None,
    ) -> HarnessResult:
        self._active_runs += 1
        self.start_mcp()
        try:
            await self.turn_recap.stop()
            return await self._run_turns(user_input, conversation=conversation, session_id=session_id)
        finally:
            self._active_runs -= 1
            if not self._active_runs and self.user_addons.reload_pending:
                self.user_addons.reload_pending = False
                notice = self.reload_user_addons()
                await self.sink.emit(ControlPlaneEventType.CONFIG_CHANGED, {"addons": notice})

    def schedule_turn_recap(self, result: HarnessResult, *, idle: Callable[[], bool]) -> None:
        if not self.config.recap_enabled:
            return
        session_id = self.session_id

        def can_recap() -> bool:
            return (
                self.session_id == session_id
                and not self._active_runs
                and not self.harness.running
                and idle()
            )

        async def emit(event_type: str, payload: dict) -> None:
            if self.session_store is not None:
                count = await asyncio.to_thread(self.session_store.transcript_message_count, session_id)
                if count:
                    payload = {**payload, "message_index": count - 1}
            if can_recap():
                await self.harness.emit(event_type, payload)

        self.turn_recap.schedule(
            result,
            model_id=self.harness.model_id,
            idle=can_recap,
            emit=emit,
        )

    def schedule_session_title(self, result: HarnessResult, *, idle: Callable[[], bool]) -> None:
        store = self.session_store
        session_id = self.session_id
        if not self.config.title_enabled or store is None or store.title_generated(session_id):
            return
        model_id = self.config.title_model or self.harness.model_id

        def can_retitle() -> bool:
            return (
                self.session_id == session_id
                and not self._active_runs
                and not self.harness.running
                and idle()
            )

        async def save(title: str) -> None:
            await asyncio.to_thread(store.set_title, session_id, title)

        async def emit(event_type: str, payload: dict) -> None:
            if can_retitle():
                await self.harness.emit(event_type, payload)

        self.session_title.schedule(
            result,
            model_id=model_id,
            session_id=session_id,
            current=can_retitle,
            save=save,
            emit=emit,
        )

    async def _run_turns(
        self,
        user_input: Optional[Content],
        *,
        conversation: Optional[List[Message]] = None,
        session_id: Optional[str] = None,
    ) -> HarnessResult:
        local_store = self.session_store
        if local_store is not None:
            directory = local_store.session_dir(session_id or self.session_id)
            if self.learning_store.session_dir != directory.resolve():
                if self.learning_loop is not None:
                    self.learning_loop.cancel()
                    await self.learning_loop.wait()
                self.learning_store = LearningStore(
                    self.workspace,
                    session_id=session_id or self.session_id,
                    max_lessons=self.config.learning.max_lessons,
                    session_dir=directory,
                )
                if self.learning_loop is not None:
                    self.learning_loop.store = self.learning_store
                for tool in self.tools:
                    if isinstance(tool, (MemoryTool, MemorySearchTool, MemoryGetTool)):
                        tool.learning_store = self.learning_store
        task_text = "" if user_input is None else text_from_content(user_input)
        self.apply_system_prompt()

        if not self.goal:
            if local_store is not None:
                self.goal = await asyncio.to_thread(local_store.checkpoint_goal, session_id or self.session_id)
            self.goal = self.goal or task_text
        try:
            result = await self.harness.run(
                user_input,
                conversation=conversation,
                session_id=session_id or self.session_id,
            )
        except BaseException:
            if self.learning_loop is not None:
                try:
                    partial = await self.persistence.load_conversation(session_id=session_id or self.session_id)
                    self.learning_loop.capture(self.harness.run_prompt or task_text, partial)
                except Exception:
                    pass
            raise
        return result

    def _checkpoint_metadata(self) -> dict[str, Any]:
        return {"goal": self.goal, "background_jobs": self.bash_jobs.running()}

    def apply_system_prompt(self) -> None:
        skills = self.skills.catalog.text if self.config.skills.enabled else ""
        base = self.base_system_prompt
        if "codemode" in self.harness.tools:
            base += "\n\n" + CODEMODE_GUIDANCE
        self.harness.system_prompt = compose_system_prompt(
            base,
            self.config.personality,
            project=_project_instructions(self.workspace),
            skills=skills,
        )

    async def wait_for_learning(self) -> None:
        if self.learning_loop is not None:
            await self.learning_loop.wait()

    async def shutdown_learning(self) -> None:
        if self.learning_loop is not None:
            await self.learning_loop.shutdown()

    async def shutdown(self) -> None:
        self.turn_recap.cancel()
        self.session_title.cancel()
        self._unsubscribe_addons()
        self._unmount_user_addons()
        steps = [
            self.user_addons.adispose,
            *(module.aclose for module in self._modules),
            self.turn_recap.stop,
            self.session_title.stop,
            self.subscriptions.stop,
            self.bash_jobs.aclose,
            self.harness.aclose,
            self.mcp.aclose,
            self.harness.inbox.close,
            self.shutdown_learning,
        ]
        try:
            close_registry = self.registry.aclose
        except AttributeError:
            close_registry = None
        if callable(close_registry):
            steps.append(close_registry)
        for step in steps:
            try:
                await step()
            except Exception:
                logger.warning("Shutdown step failed", exc_info=True)
        if self.inbox_store is not None:
            self.inbox_store.close()

    async def aclose(self) -> None:
        await self.shutdown()

    async def __aenter__(self) -> "SessionRuntime":
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.shutdown()

    async def compact_conversation(self) -> tuple[int, int]:
        await self.turn_recap.stop()
        state = self.harness.state
        if state.compactor is None:
            raise RuntimeError("No compactor is mounted on the harness.")
        messages = await self.persistence.load_conversation(session_id=self.session_id)
        before = len(messages)
        if not messages:
            return (0, 0)
        messages = self._with_system_prompt(messages)

        context_limit = state.context_limit(self.harness.model_id)
        tokens_used = estimate_prompt_tokens(messages)
        context_left = (
            max(context_limit - tokens_used, 0) if context_limit is not None else None
        )
        compacted = await state.compact(
            messages,
            turn=0,
            context_limit=context_limit,
            tokens_used=tokens_used,
            context_left=context_left,
            emit=self.sink.emit,
            manual=True,
        )
        await self.harness.notify_addons(
            "on_compact",
            turn=0,
            messages=compacted,
            context_limit=context_limit,
            tokens_used=tokens_used,
            context_left=context_left,
        )
        await self.persistence.save_conversation(
            session_id=self.session_id,
            messages=compacted,
        )
        return (before, len(compacted))

    def _with_system_prompt(self, messages: List[Message]) -> List[Message]:
        return [
            Message(role="system", content=self.harness.effective_system_prompt()),
            *(message for message in messages if message.role != "system"),
        ]

    async def context_report(self) -> ContextReport:
        messages = await self.persistence.load_conversation(session_id=self.session_id)
        return build_context_report(
            self._with_system_prompt(messages),
            context_limit=self.harness.state.context_limit(self.harness.model_id),
        )
