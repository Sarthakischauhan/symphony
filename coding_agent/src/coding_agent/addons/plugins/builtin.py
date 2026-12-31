"""The built-in tools that a bundled plugin switches on and off.

These tools ship with Symphony and are built by the host, so their names cannot be
taken by another addon. The plugin decides who gets them, like any other plugin.
"""

from __future__ import annotations

BUILTIN_TOOLS: dict[str, tuple[str, ...]] = {
    "coding-tools": ("read_file", "write_file", "patch", "bash", "search", "web_search", "codemode"),
}
PLUGIN_OF: dict[str, str] = {tool: plugin for plugin, tools in BUILTIN_TOOLS.items() for tool in tools}


__all__ = ["BUILTIN_TOOLS", "PLUGIN_OF"]
