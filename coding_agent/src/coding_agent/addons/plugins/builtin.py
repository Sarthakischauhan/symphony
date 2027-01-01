"""The built-in tools that a bundled plugin stands for, read from the plugins' own manifests.

These tools ship with Symphony and are built by the host, so their names cannot be
taken by another addon. The plugin decides who gets them, like any other plugin.
"""

from __future__ import annotations

from coding_agent.addons.plugins.manifest import ToolInfo, read_manifest
from coding_agent.extensions.roots import BUNDLED_PLUGINS


def _builtin_tools() -> dict[str, dict[str, ToolInfo]]:
    found = [read_manifest(root) for root in sorted(BUNDLED_PLUGINS.iterdir()) if root.is_dir()]
    return {item.manifest.name: item.tools for item in found if item.tools and item.addon_dir is None}


BUILTIN_TOOLS: dict[str, dict[str, ToolInfo]] = _builtin_tools()
PLUGIN_OF: dict[str, str] = {tool: plugin for plugin, tools in BUILTIN_TOOLS.items() for tool in tools}


__all__ = ["BUILTIN_TOOLS", "PLUGIN_OF"]
