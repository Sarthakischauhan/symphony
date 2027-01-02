from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Callable, Collection, List, Optional, Sequence, Union

from core_ai.registry import ModelRegistry
from core_harness.mcp_client.manager import McpManager
from core_harness.mcp_client.subscriptions import ITEM_CHARS, EventSubscriptions

from coding_agent.addons.approvals import ApprovalAddon
from coding_agent.addons.artifacts.store import ArtifactIndex
from coding_agent.addons.compaction.addon import ai_compaction_from_config
from coding_agent.addons.inbox.sqlite import SqliteInboxStore, inbox_path
from coding_agent.addons.learning.addon import LearningAddon
from coding_agent.addons.learning.loop import LearningLoop
from coding_agent.addons.learning.store import LearningStore
from coding_agent.addons.manager.discovery import load_user_addons
from coding_agent.addons.manager.runtime import UserAddonRuntime
from coding_agent.addons.manager.tool_changes import tool_change_notice
from coding_agent.addons.persistence.jsonl import JsonlPersistence, sessions_dir
from coding_agent.addons.persistence.protocol import as_local_store
from coding_agent.addons.plugins.builtin import plugin_of
from coding_agent.addons.plugins.resolve import PluginSet, ToolOrigin, resolve_plugins
from coding_agent.addons.recap import TurnRecap
from coding_agent.addons.skills.discovery import discover_skills
from coding_agent.addons.skills.registry import SkillRegistry
from coding_agent.addons.title import SessionTitle
from coding_agent.child_threads import ChildThreads
from coding_agent.config.agent_profiles import AgentProfile, load_agent_profile
from coding_agent.config.config import (
    SettingsSource,
    ensure_spawn_settings,
    resolve_coding_agent_config,
)
from coding_agent.config.paths import stats_path
from coding_agent.config.prompts import SYSTEM_PROMPT
from coding_agent.events import CodingAgentEventType
from coding_agent.extensions.diagnostics import Diagnostic
from coding_agent.modules import AgentModule
from coding_agent.session import SessionRuntime
from coding_agent.stats import default_session_roots
from coding_agent.tools.bash_jobs import BashJobs
from coding_agent.tools.codemode import CodeModeScope
from coding_agent.tools.create_artifact import CreateArtifactTool
from coding_agent.tools.mcp_tool import McpTool
from coding_agent.tools.memory import MemoryGetTool, MemorySearchTool, MemoryTool
from coding_agent.tools.toolset import build_tools
from coding_agent.widget_fields import EventFields
from core_harness import (
    EMPTY_SNAPSHOT,
    Addon,
    ControlPlaneEventType,
    CoreHarness,
    EventSink,
    ExtensionSnapshot,
    HarnessConfig,
    InboxAddon,
    Persistence,
    PersistenceAddon,
    SubagentAddon,
    Tool,
    ToolCall,
)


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
        ai_compaction_from_config(harness_config, history),
    ]
    if include_subagent:
        addons.append(SubagentAddon(configure=spawn_configure, background=True, exclude_tools=("spawn_agent", "message_agent", "browser")))
    if learning is not None:
        addons.append(LearningAddon(learning, should_review=should_review))
    return addons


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
        for tool in self.tools:
            if isinstance(tool, (MemoryTool, MemorySearchTool, MemoryGetTool)):
                tool.learning_store = self.learning_store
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

    async def _mcp_changed(self, servers: list[dict[str, Any]]) -> None:
        self.subscriptions.servers_changed()
        await self.sink.emit(ControlPlaneEventType.MCP_STATUS, {"servers": servers})

    async def _subscription_news(self, text: str, tone: str) -> None:
        await self.sink.emit(CodingAgentEventType.MCP_SUBSCRIPTION, {
            "session_id": self.session_id, "text": text, "tone": tone,
            "subscriptions": self.subscriptions.rows()})

    def start_mcp(self) -> None:
        self.mcp.start()

    async def reload_mcp(self) -> str:
        """Re-read saved MCP servers and connect additions without restarting."""
        saved = ensure_spawn_settings(self.workspace)
        self.config.mcp = saved.mcp
        names = await self.mcp.apply(saved.mcp)
        self._sync_mcp_tool()
        if not saved.mcp.enabled:
            return "MCP is disabled."
        if not names:
            return "MCP configuration reloaded."
        return "MCP configuration reloaded · connecting " + ", ".join(names) + "."

    def discover_extensions(self) -> None:
        self.plugins = (
            resolve_plugins(self.workspace) if self.config.plugins.enabled else PluginSet()
        )
        self.skills = discover_skills(self.workspace, self.config.skills, self.plugins.skill_sources)

    @property
    def skill_registry(self) -> SkillRegistry:
        return self.skills.registry

    @property
    def extension_diagnostics(self) -> tuple[Diagnostic, ...]:
        return self.plugins.diagnostics + self.skills.diagnostics

    def _load_user_addons(self, reserved_names: Collection[str]) -> ExtensionSnapshot:
        publishers = {p.addon_root: (p.name, self.sink.emit) for p in self.plugins.plugins
                      if p.enabled and p.addon_root}
        return load_user_addons(reserved_names, plugin_roots=self.plugins.addon_roots, publishers=publishers)

    def reload_extensions(self) -> str:
        saved = ensure_spawn_settings(self.workspace)
        self.config.skills, self.config.plugins = saved.skills, saved.plugins
        self.discover_extensions()
        self.apply_system_prompt()
        return self.reload_user_addons()

    def _sync_mcp_tool(self) -> None:
        explicit_allows = not self._explicit_tools or self._explicit_mcp
        allowed = self._allows("mcp") and explicit_allows
        current = next((tool for tool in self.tools if isinstance(tool, McpTool)), None)
        if not allowed or not self.mcp.enabled:
            if current is not None:
                self.harness.unregister_tool(current.name)
                self.tools[:] = [tool for tool in self.tools if tool is not current]
            return
        if current is None:
            existing = self.harness.tools.get("mcp")
            if existing is not None:
                self.harness.unregister_tool("mcp")
                self.tools[:] = [tool for tool in self.tools if tool is not existing]
            current = McpTool(self.workspace, manager=self.mcp)
            self.harness.register_tool(current)
            self.tools.append(current)
            return
        current.manager = self.mcp
        current.config = self.mcp.config
        current.refresh_description()

    def tool_origins(self) -> dict[str, ToolOrigin]:
        return self.plugins.tool_origins(self.user_addons.surface.snapshot.loaded)

    def _allows(self, tool: str) -> bool:
        return self.profile is None or self.profile.allows(tool, self.tool_origins().get(tool, ToolOrigin()).plugin)

    def _sync_builtin_tools(self) -> None:
        """Keep the built-in tools whose plugin is on and that the profile allows, in the order they were built."""
        owned_plugins = plugin_of()
        owned = {tool.name: tool for tool in self._built_tools if tool.name in owned_plugins}
        off = self.plugins.off_tools
        wanted = [tool for name, tool in owned.items() if name not in off and self._allows(name)]
        place = {tool.name: index for index, tool in enumerate(self._built_tools)}
        kept = {name: tool for name, tool in self.harness.tools.items() if name not in owned}
        kept.update((tool.name, tool) for tool in wanted)
        self.harness.tools = {name: kept[name] for name in sorted(kept, key=lambda name: place.get(name, len(place)))}
        CodeModeScope(self.tool_origins()).attach(self.harness)
        others = [tool for tool in self.tools if tool.name not in owned]
        self.tools[:] = sorted([*others, *wanted], key=lambda tool: place.get(tool.name, len(place)))

    def _install_addon_tools(self) -> None:
        for tool in self.user_addons.surface.tools:
            if not self._allows(tool.name):
                continue
            self.harness.register_tool(tool)
            self.tools.append(tool)

    def _remove_addon_tools(self) -> None:
        addon_tools = self.user_addons.surface.tools
        for tool in addon_tools:
            self.harness.unregister_tool(tool.name)
        self.tools[:] = [tool for tool in self.tools if all(tool is not item for item in addon_tools)]

    def _mount_user_addons(self) -> None:
        for addon in self.user_addons.lifecycle_addons():
            self.harness.register_addon(addon)
            self._mounted_user_addons.append(addon.name)

    def _unmount_user_addons(self) -> None:
        for name in self._mounted_user_addons:
            self.harness.unregister_addon(name)
        self._mounted_user_addons.clear()

    def reload_user_addons(self) -> str:
        if self._active_runs:
            self.user_addons.reload_pending = True
            return "Addon reload queued · it applies when the current run ends."
        surface = self.user_addons.build()
        before = set(self.harness.tools)
        self._unmount_user_addons()
        self._remove_addon_tools()
        self.user_addons.swap(surface)
        self._install_addon_tools()
        self._mount_user_addons()
        self._sync_builtin_tools()
        return tool_change_notice(before, self.harness.tools)

    def dispose_user_addons(self) -> None:
        self.turn_recap.cancel()
        self.session_title.cancel()
        self._unsubscribe_addons()
        self._unmount_user_addons()
        self.user_addons.dispose()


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
