"""Assemble a coding agent: the harness, the add-ons and tools mounted on it, and the session it serves."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, List, Optional, Sequence, Union

from core_ai.registry import ModelRegistry
from core_harness.mcp_client.manager import McpManager
from core_harness.mcp_client.subscriptions import ITEM_CHARS, EventSubscriptions

from coding_agent.addons.approvals import ApprovalAddon
from coding_agent.addons.artifacts.store import ArtifactIndex
from coding_agent.addons.inbox import SqliteInboxStore, inbox_path
from coding_agent.addons.learning.loop import LearningLoop
from coding_agent.addons.learning.store import LearningStore
from coding_agent.addons.manager.runtime import UserAddonRuntime
from coding_agent.addons.persistence.jsonl import JsonlPersistence, sessions_dir
from coding_agent.addons.persistence.protocol import as_local_store
from coding_agent.addons.persistence.stats import default_session_roots
from coding_agent.addons.plugins.builtin import plugin_of
from coding_agent.config.agent_profiles import AgentProfile, load_agent_profile
from coding_agent.config.config import (
    SettingsSource,
    ensure_spawn_settings,
    resolve_coding_agent_config,
)
from coding_agent.config.paths import stats_path
from coding_agent.config.prompts import SYSTEM_PROMPT
from coding_agent.runtime.children import ChildThreads
from coding_agent.runtime.default_addons import default_addons
from coding_agent.runtime.modules import AgentModule
from coding_agent.runtime.recap import TurnRecap
from coding_agent.runtime.session import SessionRuntime
from coding_agent.runtime.title import SessionTitle
from coding_agent.tools.bash_jobs import BashJobs
from coding_agent.tools.create_artifact import CreateArtifactTool
from coding_agent.tools.event_fields import EventFields
from coding_agent.tools.mcp_tool import McpTool
from coding_agent.tools.toolset import build_tools
from core_harness import (
    EMPTY_SNAPSHOT,
    Addon,
    CoreHarness,
    EventSink,
    InboxAddon,
    Persistence,
    Tool,
    ToolCall,
)


class CodingAgent(SessionRuntime, ChildThreads):

    def __init__(
        self,
        *,
        registry: ModelRegistry,
        model_id: str,
        workspace: Union[str, Path],
        config: SettingsSource | None = None,
        sink: Optional[EventSink] = None,
        persistence: Optional[Persistence] = None,
        session_id: Optional[str] = None,
        system_prompt: str = SYSTEM_PROMPT,
        tools: Optional[List[Tool]] = None,
        profile: Optional[AgentProfile] = None,
        addons: Optional[Sequence[Addon]] = None,
        modules: Optional[Sequence[AgentModule]] = None,
    ) -> None:
        self._explicit_tools = tools is not None
        self._explicit_mcp = any(isinstance(tool, McpTool) for tool in tools or ())
        self.workspace = Path(workspace).resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        loaded = None if config is None else resolve_coding_agent_config(config)
        self.config = ensure_spawn_settings(self.workspace, config=loaded)
        self.sink = sink or EventSink()
        self.registry = registry
        self.model_id = model_id
        self.session_id = session_id or str(uuid.uuid4())
        self.persistence = persistence or JsonlPersistence(
            sessions_dir(),
            stats_file=stats_path(),
            stats_roots=default_session_roots(),
        )
        self.goal = ""
        local_store = as_local_store(self.persistence)
        if local_store is not None:
            local_store.checkpoint_metadata = self._checkpoint_metadata
        self.profile = profile
        self.base_system_prompt = system_prompt.rstrip()
        if profile and profile.instructions:
            self.base_system_prompt += "\n\nAgent profile instructions:\n" + profile.instructions
        self.unattended = self.config.unattended
        self.learning_store = LearningStore(
            self.workspace,
            session_id=self.session_id,
            max_lessons=self.config.learning.max_lessons,
            session_dir=self._session_dir(self.session_id),
        )
        self.learning_loop = (
            LearningLoop(
                self.learning_store,
                registry=registry,
                model_id=model_id,
                max_output_tokens=self.config.learning.max_output_tokens,
                context_limit=self.config.learning.context_limit,
                context_max_chars=self.config.learning.context_max_chars,
            )
            if self.config.learning.enabled
            else None
        )
        self.discover_extensions()
        self.bash_jobs = BashJobs(
            sessions_dir() / "jobs",
            max_seconds=self.config.tools.bash.max_background_seconds,
        )
        self.mcp = McpManager(
            self.config.mcp, workspace=self.workspace, on_change=self._mcp_changed,
        )
        self.tools = tools if tools is not None else build_tools(
            self.workspace,
            config=self.config.tools,
            learning_enabled=self.config.learning.enabled,
            unattended=self.unattended,
            bash_jobs=self.bash_jobs,
            learning_store=self.learning_store,
            mcp_manager=self.mcp,
            thread_store=self.session_store,
        )
        self._built_tools = () if self._explicit_tools else tuple(self.tools)
        self._bind_learning_store()
        include_subagent = tools is None
        mounted_addons = default_addons(
            persistence=self.persistence,
            harness_config=self.config.harness,
            spawn_configure=self._spawn_child_config if include_subagent else None,
            include_subagent=include_subagent,
            learning=self.learning_loop,
        )
        self.approval = ApprovalAddon(
            self.workspace, self.sink, approvals=self.config.approvals, unattended=self.unattended
        )
        mounted_addons.append(self.approval)
        self.artifacts = (
            ArtifactIndex(local_store.root, self.workspace)
            if local_store is not None else None
        )
        self.inbox_store: Optional[SqliteInboxStore] = (
            SqliteInboxStore(inbox_path()) if local_store is not None else None
        )
        if self.inbox_store is not None:
            mounted_addons.append(InboxAddon(self.inbox_store))
        if addons:
            mounted_addons.extend(addons)
        self.harness = CoreHarness(
            registry=registry,
            model_id=model_id,
            system_prompt=self.base_system_prompt + "\n",
            config=self.config.harness,
            model_settings=self.config.model_settings,
            tools=self.tools,
            sink=self.sink,
            session_id=self.session_id,
            agent_id=self.session_id,
            addons=mounted_addons,
            approver=None if self.unattended else self._approve,
        )
        for tool in self.tools:
            if isinstance(tool, CreateArtifactTool):
                tool.index = self.artifacts
                tool.owner = self.harness
        self.bash_jobs.bind(self.harness)
        self.subscriptions = EventSubscriptions(
            manager=self.mcp,
            inbox=self.harness.inbox,
            announce=self._subscription_news,
            session_dir=self._session_dir,
            session_id=self.session_id,
            item_chars=min(ITEM_CHARS, self.harness.tool_result_max_chars or ITEM_CHARS),
        )
        self._mounted_user_addons: list[str] = []
        self._modules: tuple[AgentModule, ...] = tuple(modules or ())
        self.user_addons = UserAddonRuntime(
            builtin_tool_names={*self.harness.tools, "mcp", *plugin_of()},
            reserved_names=tuple(addon.name for addon in self.harness.addons),
            loader=self._load_user_addons if include_subagent else lambda _names: EMPTY_SNAPSHOT,
        )
        self._install_addon_tools()
        self._mount_user_addons()
        for module in self._modules:
            module.setup(self)
        if profile:
            listed = set(profile.tools or ())
            if unknown := listed - set(self.harness.tools):
                raise ValueError(f"unknown profile tools: {', '.join(sorted(unknown))}")
            owned_plugins = plugin_of()
            self.plugins.require({*(profile.plugins or ()), *(owned_plugins[name] for name in listed & self.plugins.off_tools)})
            self.harness.tools = {name: tool for name, tool in self.harness.tools.items() if self._allows(name)}
            self.tools[:] = [tool for tool in self.tools if self._allows(tool.name)]
        self._sync_builtin_tools()
        self._unsubscribe_addons = self.sink.subscribe(self.user_addons.on_event)
        self._active_runs = 0
        self.turn_recap = TurnRecap(registry)
        self.session_title = SessionTitle(registry)
        self.apply_system_prompt()

    async def _approve(self, call: ToolCall) -> bool:
        return await self.approval.approve(call, sink=self.harness.sink, emit=self.harness.emit)


def build_agent(
    *,
    workspace: Union[str, Path],
    sink: Optional[EventSink] = None,
    model_id: Optional[str] = None,
    session_id: Optional[str] = None,
    enable_learning: Optional[bool] = None,
    config: Optional[SettingsSource] = None,
    client: str = "",
    profile_name: Optional[str] = None,
) -> CodingAgent:
    from core_ai import build_default_registry, default_model_id

    registry = build_default_registry()
    loaded = None if config is None else resolve_coding_agent_config(config)
    overrides: dict[str, Any] = {}
    if enable_learning is not None:
        overrides["learning"] = {"enabled": enable_learning}
    resolved = ensure_spawn_settings(
        workspace,
        config=loaded,
        overrides=overrides or None,
    )
    profile = load_agent_profile(workspace, profile_name) if profile_name else None
    store = JsonlPersistence(
        sessions_dir(client=client),
        stats_file=stats_path(),
        stats_roots=default_session_roots(),
    )
    agent = CodingAgent(
        registry=registry,
        model_id=default_model_id(registry, model_id or (profile.model if profile else "") or resolved.last_model),
        profile=profile,
        workspace=workspace,
        sink=sink,
        session_id=session_id,
        config=resolved,
        persistence=store,
    )
    store.client = client
    store.fields = EventFields()
    store.fields.bind(agent)
    return agent
