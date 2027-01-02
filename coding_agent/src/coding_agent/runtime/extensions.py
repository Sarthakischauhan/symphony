"""Keep a live agent's tools, prompt and MCP servers in step with its plugins, skills and addons."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Collection, List, Optional

from core_harness.mcp_client.manager import McpManager
from core_harness.mcp_client.subscriptions import EventSubscriptions

from coding_agent.config.agent_profiles import AgentProfile
from coding_agent.config.config import CodingAgentConfig, ensure_spawn_settings
from coding_agent.config.personalities import compose_system_prompt
from coding_agent.config.prompts import CODEMODE_GUIDANCE
from coding_agent.extensions.diagnostics import Diagnostic
from coding_agent.extensions.plugins.builtin import plugin_of
from coding_agent.extensions.plugins.resolve import PluginSet, ToolOrigin, resolve_plugins
from coding_agent.extensions.skills.discovery import SkillSet, discover_skills
from coding_agent.extensions.skills.registry import SkillRegistry
from coding_agent.extensions.user_addons.discovery import load_user_addons
from coding_agent.extensions.user_addons.runtime import UserAddonRuntime
from coding_agent.extensions.user_addons.tool_changes import tool_change_notice
from coding_agent.runtime.events import CodingAgentEventType
from coding_agent.tools.codemode import CodeModeScope
from coding_agent.tools.mcp_tool import McpTool
from core_harness import ControlPlaneEventType, CoreHarness, EventSink, ExtensionSnapshot, Tool

_PROJECT_INSTRUCTION_BYTES = 8_000


class ExtensionRuntime:

    workspace: Path
    config: CodingAgentConfig
    profile: Optional[AgentProfile]
    sink: EventSink
    session_id: str
    base_system_prompt: str
    harness: CoreHarness
    tools: List[Tool]
    plugins: PluginSet
    skills: SkillSet
    user_addons: UserAddonRuntime
    mcp: McpManager
    subscriptions: EventSubscriptions
    _active_runs: int
    _built_tools: tuple[Tool, ...]
    _explicit_tools: bool
    _explicit_mcp: bool
    _mounted_user_addons: list[str]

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

    async def _mcp_changed(self, servers: list[dict[str, Any]]) -> None:
        self.subscriptions.servers_changed()
        await self.sink.emit(ControlPlaneEventType.MCP_STATUS, {"servers": servers})

    async def _subscription_news(self, text: str, tone: str) -> None:
        await self.sink.emit(CodingAgentEventType.MCP_SUBSCRIPTION, {
            "session_id": self.session_id, "text": text, "tone": tone,
            "subscriptions": self.subscriptions.rows()})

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

    def tool_origins(self) -> dict[str, ToolOrigin]:
        return self.plugins.tool_origins(self.user_addons.surface.snapshot.loaded)

    def reload_extensions(self) -> str:
        saved = ensure_spawn_settings(self.workspace)
        self.config.skills, self.config.plugins = saved.skills, saved.plugins
        self.discover_extensions()
        self.apply_system_prompt()
        return self.reload_user_addons()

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

    def _load_user_addons(self, reserved_names: Collection[str]) -> ExtensionSnapshot:
        publishers = {p.addon_root: (p.name, self.sink.emit) for p in self.plugins.plugins
                      if p.enabled and p.addon_root}
        return load_user_addons(reserved_names, plugin_roots=self.plugins.addon_roots, publishers=publishers)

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


__all__ = ["ExtensionRuntime"]
