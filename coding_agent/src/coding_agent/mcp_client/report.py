"""Plain-text views of MCP state shared by the TUI, the CLI and protocol hosts."""

from __future__ import annotations

from typing import Any, Iterable, Mapping

STATE_GLYPHS = {
    "connected": "●",
    "connecting": "◌",
    "needs_auth": "◐",
    "failed": "✕",
    "disabled": "○",
    "stopped": "○",
}
STATE_LABELS = {
    "connected": "connected",
    "connecting": "connecting…",
    "needs_auth": "needs sign-in",
    "failed": "failed",
    "disabled": "disabled",
    "stopped": "not started",
}


def call_label(arguments: Mapping[str, Any]) -> str:
    """``github › create_issue`` for a call, ``describe github/x`` or ``list`` otherwise."""
    action = str(arguments.get("action") or "").strip()
    server = str(arguments.get("server") or "").strip()
    tool = str(arguments.get("tool") or "").strip()
    if action == "call" and server and tool:
        return f"{server} › {tool}"
    if action == "describe":
        return f"describe {server}/{tool}".rstrip("/")
    if action == "list":
        return f"list {server}".strip()
    return " ".join(part for part in (action, server, tool) if part)


def count_label(summaries: Iterable[Mapping[str, Any]]) -> str:
    """``2/3 connected`` for the status line, or ``""`` with no servers."""
    items = [item for item in summaries if item.get("state") != "disabled"]
    if not items:
        return ""
    connected = sum(item.get("state") == "connected" for item in items)
    waiting = sum(item.get("state") == "needs_auth" for item in items)
    label = f"{connected}/{len(items)} connected"
    if waiting:
        label += f" · {waiting} need sign-in"
    return label


def servers_report(summaries: Iterable[Mapping[str, Any]]) -> str:
    items = list(summaries)
    if not items:
        return (
            "No MCP servers configured.\n"
            "Add one with: symphony mcp add <name> -- <command> [args...]\n"
            "          or: symphony mcp add <name> --url https://example.com/mcp"
        )
    lines = [f"MCP servers · {count_label(items) or 'all disabled'}"]
    for item in items:
        state = str(item.get("state") or "")
        line = f"{STATE_GLYPHS.get(state, '?')} {item.get('name')}  {item.get('transport')}  {STATE_LABELS.get(state, state)}"
        if state == "connected":
            line += f" · {item.get('tool_count', 0)} tools"
        if item.get("error") and state != "connected":
            line += f" · {item.get('error')}"
        lines.append(line)
        tools = item.get("tools") or []
        if tools:
            lines.append("    " + ", ".join(str(tool.get("name")) for tool in tools))
    return "\n".join(lines)
