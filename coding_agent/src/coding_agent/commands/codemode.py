from __future__ import annotations

from typing import TYPE_CHECKING

from coding_agent.tools.codemode import CodeModeTool

if TYPE_CHECKING:
    from coding_agent.agent import CodingAgent


def codemode_report(agent: CodingAgent | None) -> str:
    if agent is None:
        return "Code Mode · Start a session to check tool availability."
    tools = agent.harness.tools
    mode = tools.get("codemode")
    if not isinstance(mode, CodeModeTool):
        if not agent.config.tools.codemode:
            return "Code Mode · Disabled. Set tools.codemode to true in config.json and restart."
        return "Code Mode · Unavailable in this session. Check the active profile's tools."
    names = [name for name in mode.names if name in tools]
    lines = [
        "Code Mode · Enabled",
        "Symphony can run Python to chain calls, repeat work and filter results before the model reads them.",
        "Ask in chat to use Code Mode for a task. This command only shows help.",
    ]
    if "read_file" in names:
        lines.append("Try asking: Use Code Mode to compare README.md and docs/README.md and list shared headings.")
    if "mcp" in names:
        lines.append("MCP: discover, describe and call server tools with the usual approvals.")
    lines.append("Available tools: " + (", ".join(names) or "none"))
    return "\n".join(lines)
