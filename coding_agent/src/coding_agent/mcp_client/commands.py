"""``/mcp [login|logout|reconnect <server>|reload]`` for hosts that answer with text."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from core_harness.mcp_client.manager import McpManager

from coding_agent.mcp_client.report import STATE_LABELS, servers_report

USAGE = "Usage: /mcp [reload | login|logout|reconnect <server>]"


async def run_mcp_command(
    manager: McpManager,
    argument: str,
    *,
    wait: float = 15.0,
    reload: Callable[[], Awaitable[str]] | None = None,
) -> str:
    action, _, name = argument.strip().partition(" ")
    action, name = action.lower(), name.strip()
    if action == "reload":
        if name or reload is None:
            return USAGE
        return await reload()
    if not action:
        manager.start()
        await manager.wait_settled(wait)
        return servers_report(manager.summaries())
    if action not in {"login", "logout", "reconnect"} or not name:
        return USAGE
    if manager.get(name) is None:
        known = ", ".join(sorted(manager.names())) or "none configured"
        return f"No MCP server named {name!r} (servers: {known})."
    if action == "logout":
        removed = manager.logout(name)
        await manager.reconnect(name)
        return f"Signed out of {name}." if removed else f"No saved sign-in for {name}."
    if action == "login":
        try:
            status = await manager.login(name)
        except ValueError as exc:
            return str(exc)
    else:
        await manager.reconnect(name)
        status = await manager.get(name).wait_settled(wait)  # type: ignore[union-attr]
    detail = f" · {len(status.tools)} tools" if status.state == "connected" else (
        f" · {status.error}" if status.error else ""
    )
    return f"{name}: {STATE_LABELS.get(status.state, status.state)}{detail}"
