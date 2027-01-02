"""The built-in tools that a bundled plugin stands for, read from the plugins' own manifests.

These tools ship with Symphony and are built by the host, so their names cannot be
taken by another addon. The plugin decides who gets them, like any other plugin.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING

from coding_agent.extensions.plugins.manifest import ToolInfo, read_manifest
from coding_agent.extensions.roots import BUNDLED_PLUGINS

if TYPE_CHECKING:
    BUILTIN_TOOLS: dict[str, dict[str, ToolInfo]]
    PLUGIN_OF: dict[str, str]


@lru_cache(maxsize=1)
def builtin_tools() -> dict[str, dict[str, ToolInfo]]:
    found = [read_manifest(root) for root in sorted(BUNDLED_PLUGINS.iterdir()) if root.is_dir()]
    return {item.manifest.name: item.tools for item in found if item.tools and item.addon_dir is None}


@lru_cache(maxsize=1)
def plugin_of() -> dict[str, str]:
    return {tool: plugin for plugin, tools in builtin_tools().items() for tool in tools}


def __getattr__(name: str) -> object:
    if name == "BUILTIN_TOOLS":
        return builtin_tools()
    if name == "PLUGIN_OF":
        return plugin_of()
    raise AttributeError(f"module 'coding_agent.extensions.plugins.builtin' has no attribute {name!r}")


__all__ = ["BUILTIN_TOOLS", "PLUGIN_OF", "builtin_tools", "plugin_of"]
