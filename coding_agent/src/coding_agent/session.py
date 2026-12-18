from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable, List, Optional

from core_ai.content import text_from_content
from core_ai.registry import ModelRegistry
from core_ai.types import Content, Message

from coding_agent.addons.approvals import ApprovalAddon
from coding_agent.addons.artifacts.addon import ArtifactsAddon
from coding_agent.addons.inbox.sqlite import SqliteInboxStore
from coding_agent.addons.learning.addon import SessionMemoryAddon
from coding_agent.addons.learning.loop import LearningLoop
from coding_agent.addons.learning.store import LearningStore
from coding_agent.addons.manager.runtime import UserAddonRuntime
from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.addons.recap import TurnRecap
from coding_agent.addons.skills.discovery import SkillSet
from coding_agent.config.agent_profiles import load_agent_profile
from coding_agent.config.config import CodingAgentConfig
from coding_agent.config.personalities import compose_system_prompt
from coding_agent.config.prompts import SANDBOX_PROMPT
from coding_agent.mcp_client.manager import McpManager
from coding_agent.sandbox.executor import Executor
from coding_agent.tools.bash_jobs import BashJobs
from coding_agent.tools.memory import MemoryGetTool, MemorySearchTool, MemoryTool
from core_harness import (
    ChildConfig,
    ContextReport,
    ControlPlaneEventType,
    CoreHarness,
    EventSink,
    HarnessResult,
    Persistence,
    Tool,
    build_context_report,
    estimate_prompt_tokens,
)

_PROJECT_INSTRUCTION_BYTES = 8_000


def _project_instructions(workspace: Path) -> str:
    path = Path(workspace) / "AGENTS.md"
    if path.is_symlink() or not path.is_file():
        return ""
    try:
        if path.stat().st_size > _PROJECT_INSTRUCTION_BYTES:
            return ""
        raw = path.read_bytes()
    except OSError:
        return ""
    return _instruction_block(raw)


def sandbox_instructions(executor: Executor) -> str:
    path = executor.resolve("AGENTS.md")
    entry = executor.stat(path)
    if entry is None or entry.kind != "file" or entry.size > _PROJECT_INSTRUCTION_BYTES:
        return SANDBOX_PROMPT
    with executor.read_file(path) as handle:
        project = _instruction_block(handle.read())
    return f"{SANDBOX_PROMPT}\n\n{project}".rstrip()


def _instruction_block(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        return ""
    text = text.replace("\r\n", "\n").replace("\x00", "").strip()
    if not text:
        return ""
    return (
        "Project instructions (from AGENTS.md; the user's request outranks them):\n"
        + text
    )


class SessionRuntime:

    workspace: Path
    executor: Executor
    sandbox_instructions: str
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
    skills: SkillSet
    bash_jobs: BashJobs
    tools: List[Tool]
    approval: ApprovalAddon
    artifacts: Optional[ArtifactsAddon]
    inbox_store: Optional[SqliteInboxStore]
    harness: CoreHarness
    user_addons: UserAddonRuntime
    mcp: McpManager
    turn_recap: TurnRecap
    _active_runs: int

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
        namespaces = getattr(self.registry, "namespaces", lambda: ())()
        if namespaces and selected_provider not in namespaces:
            raise ValueError(f"Child provider {selected_provider!r} is not configured; no fallback was used.")
        if child_profile and child_profile.tools is not None:
            unavailable = set(child_profile.tools) - (set(self.harness.tools) - {"spawn_agent", "message_agent"})
            if unavailable:
                raise ValueError(f"child profile requests unavailable tools: {', '.join(sorted(unavailable))}")
        return ChildConfig(
            model_id=mid or None,
            system_prompt=(self.config.harness.subagent_system_prompt + "\n\n" + child_profile.instructions) if child_profile and child_profile.instructions else None,
            tool_names=child_profile.tools if child_profile else None,
            max_turns=turns,
            sink=self.sink,
            addon_factory=self._child_addons,
        )

    @property
    def session_store(self) -> Optional[JsonlPersistence]:
        return self.persistence if isinstance(self.persistence, JsonlPersistence) else None

    def _session_dir(self, session_id: str) -> Optional[Path]:
        store = self.session_store
        return store.session_dir(session_id) if store is not None else None

    def session_costs(self, session_id: str) -> dict[str, float]:
        store = self.session_store
        return store.session_costs(session_id) if store is not None else {}

    def bind_session(self, session_id: str) -> None:
        self.turn_recap.cancel()
        self.session_id = session_id
        self.harness.session_id = session_id
        self.learning_store.bind_session(session_id, self._session_dir(session_id))

    def _child_addons(self, parent: CoreHarness) -> list:
        from coding_agent.agent import default_addons

        addons = default_addons(
            persistence=self.persistence,
            harness_config=parent.config,
            compaction=self.config.compaction,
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
        gate = self.approval.fork_for_child(parent)
        artifacts = self.artifacts.fork_for_child(parent) if self.artifacts is not None else None
        return addons + [addon for addon in (gate, artifacts) if addon is not None]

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

    async def _run_turns(
        self,
        user_input: Optional[Content],
        *,
        conversation: Optional[List[Message]] = None,
        session_id: Optional[str] = None,
    ) -> HarnessResult:
        if isinstance(self.persistence, JsonlPersistence):
            directory = self.persistence.session_dir(session_id or self.session_id)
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
            goal = getattr(self.persistence, "checkpoint_goal", None)
            if callable(goal):
                self.goal = await asyncio.to_thread(goal, session_id or self.session_id)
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
                    self.learning_loop.capture(task_text, partial)
                except Exception:
                    pass
            raise
        return result

    def _checkpoint_metadata(self) -> dict[str, Any]:
        host_jobs = {} if self.executor.isolated else self.bash_jobs.running()
        return {"goal": self.goal, "background_jobs": host_jobs}

    def apply_system_prompt(self) -> None:
        skills = self.skills.catalog.text if self.config.skills.enabled else ""
        self.harness.system_prompt = compose_system_prompt(
            self.base_system_prompt,
            self.config.personality,
            project=self.sandbox_instructions or _project_instructions(self.workspace),
            skills=skills,
        )

    async def wait_for_learning(self) -> None:
        if self.learning_loop is not None:
            await self.learning_loop.wait()

    async def shutdown_learning(self) -> None:
        if self.learning_loop is not None:
            await self.learning_loop.shutdown()

    async def shutdown(self) -> None:
        await self.turn_recap.stop()
        await self.mcp.aclose()
        await self.harness.inbox.close()
        await self.shutdown_learning()
        await self.registry.aclose()
        if self.inbox_store is not None:
            self.inbox_store.close()

    async def compact_conversation(self) -> tuple[int, int]:
        await self.turn_recap.stop()
        state = self.harness.state
        if state.compactor is None:
            raise RuntimeError("No compactor is mounted on the harness.")
        messages = await self.persistence.load_conversation(session_id=self.session_id)
        before = len(messages)
        if not messages:
            return (0, 0)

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

    async def context_report(self) -> ContextReport:
        messages = await self.persistence.load_conversation(session_id=self.session_id)
        messages = [
            Message(role="system", content=self.harness.system_prompt),
            *(message for message in messages if message.role != "system"),
        ]
        return build_context_report(
            messages,
            context_limit=self.harness.state.context_limit(self.harness.model_id),
        )
