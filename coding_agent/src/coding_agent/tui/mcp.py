"""``/mcp``: every configured MCP server, its state and its tools.

The modal renders the summaries carried by ``mcp_status`` events and
re-renders when a new one arrives, so a server that finishes connecting while
the modal is open updates in place. Keys act on the selected server:
``r`` reconnects, ``l`` signs in (opens the browser), ``x`` signs out,
and ``u`` reloads the saved server list.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical
from textual.widgets import Static

from coding_agent.commands.mcp_report import STATE_GLYPHS, STATE_LABELS, count_label
from coding_agent.tui.base import EmptyState, ModalBase, ModalCloseButton, ModalScroll
from coding_agent.tui.responsive import NARROW_WIDTH
from coding_agent.tui.theme import EXTENSIONS_MODAL_CSS

Summary = Mapping[str, Any]
Action = Callable[[str, str], None]

MCP_MODAL_CSS = EXTENSIONS_MODAL_CSS + """
McpModal {
    align: center middle;
    background: rgba(0, 0, 0, 0.68);
}
.mcp-card.selected {
    border-left: thick $palette-type;
}
.mcp-status-connected {
    color: $palette-string;
}
.mcp-status-connecting {
    color: $palette-number;
}
.mcp-status-needs_auth {
    color: $palette-number;
}
.mcp-status-failed {
    color: $palette-keyword;
}
.mcp-status-disabled, .mcp-status-stopped {
    color: $palette-muted;
}
.mcp-tool-row {
    width: 100%;
    height: auto;
    color: $palette-subtext;
}
.mcp-error {
    width: 100%;
    height: auto;
    margin-top: 1;
    color: $palette-keyword;
}
.mcp-hint {
    width: 100%;
    height: auto;
    margin-top: 1;
    color: $palette-number;
}
"""

TOOL_ROWS = 40


def _first_line(text: str, limit: int = 110) -> str:
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def server_card(summary: Summary, *, selected: bool) -> Vertical:
    state = str(summary.get("state") or "")
    name = str(summary.get("name") or "")
    children: list[Any] = []
    header = Horizontal(
        Static(f"{STATE_GLYPHS.get(state, '?')} {name}", classes="extension-name", markup=False),
        Static(str(summary.get("transport") or ""), classes="extension-origin", markup=False),
        Static(
            STATE_LABELS.get(state, state).upper()
            + (f" · {summary.get('tool_count', 0)} TOOLS" if state == "connected" else ""),
            classes=f"extension-status mcp-status-{state}",
            markup=False,
        ),
        classes="extension-card-header",
    )
    children.append(header)
    server_name = str(summary.get("server_name") or "")
    if server_name:
        version = str(summary.get("server_version") or "")
        children.append(Static(f"{server_name} {version}".strip(), classes="extension-description", markup=False))
    error = str(summary.get("error") or "")
    if error and state not in {"connected", "needs_auth"}:
        children.append(Static(error, classes="mcp-error", markup=False))
    if state == "needs_auth":
        children.append(Static("Press l to sign in in your browser.", classes="mcp-hint", markup=False))
    url = str(summary.get("authorize_url") or "")
    if url and state == "connecting":
        children.append(Static(f"Waiting for sign-in. If no browser opened, visit:\n{url}", classes="mcp-hint", markup=False))
    if summary.get("events"):
        children.append(Static(f"Sends events. See them with /mcp events {name}", classes="mcp-tool-row", markup=False))
    tools: Sequence[Summary] = summary.get("tools") or ()
    for tool in tools[:TOOL_ROWS]:
        hint = " · read-only" if tool.get("read_only") else (" · destructive" if tool.get("destructive") else "")
        description = _first_line(str(tool.get("description") or ""))
        children.append(Static(
            f"  {tool.get('name')}{hint}" + (f" — {description}" if description else ""),
            classes="mcp-tool-row",
            markup=False,
        ))
    if len(tools) > TOOL_ROWS:
        children.append(Static(f"  … {len(tools) - TOOL_ROWS} more tools", classes="mcp-tool-row", markup=False))
    children.append(Static(str(summary.get("target") or ""), classes="extension-path", markup=False))
    card = Vertical(*children, classes="extension-card mcp-card" + (" selected" if selected else ""), id=f"mcp-card-{name}")
    return card


class McpModal(ModalBase[None]):
    CSS = MCP_MODAL_CSS

    BINDINGS = [
        Binding("up,k", "move(-1)", "Previous", show=False, priority=True),
        Binding("down,j", "move(1)", "Next", show=False, priority=True),
        Binding("r", "act('reconnect')", "Reconnect", show=False),
        Binding("l", "act('login')", "Sign in", show=False),
        Binding("x", "act('logout')", "Sign out", show=False),
        Binding("u", "reload_saved", "Reload", show=False),
    ]

    def __init__(self, summaries: Sequence[Summary], on_action: Action) -> None:
        super().__init__()
        self.summaries = list(summaries)
        self.on_action = on_action
        self.selected = 0

    @property
    def selected_name(self) -> str:
        if not self.summaries:
            return ""
        return str(self.summaries[min(self.selected, len(self.summaries) - 1)].get("name") or "")

    def compose(self):  # type: ignore[no-untyped-def]
        with Container(id="extensions-pane", classes="modal-pane"):
            with Horizontal(id="extensions-header"):
                yield Static("MCP servers", id="extensions-title")
                yield Static(count_label(self.summaries) or "none", id="extensions-counter", markup=False)
                yield ModalCloseButton("Esc  close", id="modal-close")
            yield Static(
                "Servers from mcp.servers in ~/.symphony/config.json · the agent reaches them through its mcp tool",
                id="extensions-subtitle",
                markup=False,
            )
            with ModalScroll(id="extensions-body", classes="modal-body"):
                if not self.summaries:
                    yield EmptyState(
                        "No MCP servers configured",
                        "Add one with: symphony mcp add <name> -- <command> [args]  or  symphony mcp add <name> --url <url>",
                    )
                for index, summary in enumerate(self.summaries):
                    yield server_card(summary, selected=index == self.selected)
            yield Static(
                "r reconnect  ·  l sign in  ·  Esc" if self.app.size.width < NARROW_WIDTH else
                "↑↓ select   ·   r reconnect   ·   l sign in   ·   x sign out   ·   u reload   ·   Esc close",
                classes="modal-footer",
            )

    async def update_servers(self, summaries: Sequence[Summary]) -> None:
        name = self.selected_name
        self.summaries = list(summaries)
        names = [str(item.get("name") or "") for item in self.summaries]
        self.selected = names.index(name) if name in names else 0
        await self.recompose()
        self._reveal()

    def _reveal(self) -> None:
        name = self.selected_name
        if not name:
            return
        for card in self.query(".mcp-card"):
            card.set_class(card.id == f"mcp-card-{name}", "selected")
            if card.id == f"mcp-card-{name}":
                card.scroll_visible(animate=False)

    def action_move(self, step: int) -> None:
        if not self.summaries:
            return
        self.selected = (self.selected + step) % len(self.summaries)
        self._reveal()

    def action_act(self, action: str) -> None:
        name = self.selected_name
        if name:
            self.on_action(action, name)

    def action_reload_saved(self) -> None:
        self.on_action("reload", "")


class McpStatusTracker:

    def __init__(self, app: Any) -> None:
        self.app = app
        self.summaries: list[Summary] = []
        self._states: dict[str, str] = {}

    def changed(self, summaries: Sequence[Summary]) -> None:
        self.summaries = list(summaries)
        for item in self.summaries:
            name = str(item.get("name") or "")
            state = str(item.get("state") or "")
            previous = self._states.get(name)
            self._states[name] = state
            if state == previous:
                continue
            if state == "failed":
                self.app.add_notice(f"MCP · {name} failed: {item.get('error') or 'unknown error'}", "warning")
            elif state == "needs_auth":
                self.app.add_notice(f"MCP · {name} needs sign-in. Run /mcp and press l, or /mcp login {name}.", "warning")
            elif state == "connected" and previous in {"needs_auth", "failed"}:
                self.app.add_notice(f"MCP · {name} connected · {item.get('tool_count', 0)} tools")
        for screen in self.app.screen_stack:
            if isinstance(screen, McpModal):
                self.app.run_worker(screen.update_servers(self.summaries), group="mcp-modal")


def open_mcp_modal(app: Any) -> None:
    agent = app._agent
    if agent is None:
        summaries: list[Summary] = []
    else:
        agent.start_mcp()
        summaries = agent.mcp.summaries()

    def act(action: str, name: str) -> None:
        run_mcp_action(app, action, name)

    app.push_screen(McpModal(summaries, act))


def run_mcp_action(app: Any, action: str, name: str) -> None:
    agent = app._agent
    if agent is None:
        return
    manager = agent.mcp
    if action == "reload":
        app.run_worker(_reload_saved(app), group="mcp-reload", exclusive=True)
        return
    connection = manager.get(name)
    if connection is None:
        return
    if action in {"login", "logout"} and connection.config.transport == "stdio":
        app.notify(f"{name} is a stdio server; it has no sign-in.", severity="warning")
        return

    async def work() -> None:
        if action == "reconnect":
            await manager.reconnect(name)
        elif action == "login":
            app.notify(f"Opening your browser to sign in to {name}…")
            status = await manager.login(name)
            if status.state != "connected":
                app.notify(f"{name}: {status.error or status.state}", severity="warning")
        elif action == "logout":
            removed = manager.logout(name)
            app.notify(f"Signed out of {name}." if removed else f"No saved sign-in for {name}.")
            await manager.reconnect(name)

    app.run_worker(work(), group=f"mcp-{name}", exclusive=True)


async def _reload_saved(app: Any) -> None:
    agent = app._agent
    if agent is None:
        return
    app.notify(await agent.reload_mcp())
