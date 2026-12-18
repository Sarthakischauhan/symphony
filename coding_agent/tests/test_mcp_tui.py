"""The TUI side of MCP: the call card, its detail view, status notices and /mcp."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.mcp import McpModal
from coding_agent.tui.transcript import Notice
from coding_agent.tui.widgets.call import McpToolWidget, make_tool_widget
from coding_agent.tui.widgets.modal import ToolCallModal

# Set to a directory to keep SVG screenshots of the cards and the modal.
SHOTS = os.environ.get("SYMPHONY_TEST_SHOTS", "")


def _shot(app: CodingAgentApp, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        app.save_screenshot(str(Path(SHOTS) / name))


def _lines(widget: Any) -> list[str]:
    return [widget.render_line(y).text.rstrip() for y in range(widget.size.height)]


def _text(widget: Any) -> str:
    return "\n".join(_lines(widget))


def _app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CodingAgentApp:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    return CodingAgentApp(workspace=tmp_path)


def _stream_call(presenter: Any, call_id: str, arguments: dict[str, Any]) -> str:
    activity = {"verb": "Calling", "reason": "Use the calculator"}
    raw = json.dumps({"activity": activity, **arguments})
    presenter.handle("tool_call_started", {"tool_call_id": call_id, "tool_name": "mcp"})
    for start in range(0, len(raw), 17):
        presenter.handle("tool_call_delta", {"tool_call_id": call_id, "delta": raw[start:start + 17]})
    return raw


def test_make_tool_widget_picks_the_mcp_card() -> None:
    assert isinstance(make_tool_widget("c1", "mcp"), McpToolWidget)


def test_mcp_card_streams_runs_and_opens_its_detail(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)
    call = {"action": "call", "server": "calculator", "tool": "add", "arguments": {"a": 20, "b": 22}}

    async def run() -> None:
        async with app.run_test(size=(110, 36)) as pilot:
            await pilot.pause()
            presenter = app._presenter
            assert presenter is not None
            presenter.handle("run_started", {"run_id": "r1"})
            raw = _stream_call(presenter, "m1", call)
            await pilot.pause(0.1)
            (card,) = app.query(McpToolWidget)
            header = _text(card._tool_label)
            assert "{" not in header
            assert "MCP calculator › add" in header

            presenter.handle("tool_execution_started", {"tool_call_id": "m1", "tool_name": "mcp", "arguments": json.loads(raw)})
            presenter.handle("tool_execution_completed", {
                "tool_call_id": "m1", "tool_name": "mcp", "status": "success", "result": '{"sum": 42, "inputs": [20, 22]}',
            })
            await pilot.pause(0.1)
            assert card.status == "done"
            card.collapsed = False
            await pilot.pause(0.1)
            body = _text(card._body)
            assert '{"a": 20, "b": 22}' in body
            assert '◇  {"sum": 42, "inputs": [20, 22]}' in body

            card.open_detail()
            await pilot.pause(0.2)
            modal = app.screen
            assert isinstance(modal, ToolCallModal)
            assert [name for name, _view in card.detail_views()] == ["Result", "Arguments", "Schema", "Raw"]
            assert card.detail_request().plain == "calculator › add"
            pretty = card.detail_rows()[0]
            assert '"sum": 42' in str(pretty.code if hasattr(pretty, "code") else pretty)
            _shot(app, "mcp-detail.svg")
            await pilot.press("escape")
            await pilot.pause(0.1)
            _shot(app, "mcp-card.svg")

    asyncio.run(run())


def test_failed_and_list_cards(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=(110, 36)) as pilot:
            await pilot.pause()
            presenter = app._presenter
            assert presenter is not None
            presenter.handle("run_started", {"run_id": "r1"})
            _stream_call(presenter, "l1", {"action": "list"})
            presenter.handle("tool_execution_completed", {
                "tool_call_id": "l1", "tool_name": "mcp", "status": "success",
                "result": "calculator (stdio) — connected, 1 tool\n  - add: Add\n\ngithub (stdio) — failed: missing",
            })
            _stream_call(presenter, "f1", {"action": "call", "server": "github", "tool": "create_issue", "arguments": {}})
            presenter.handle("tool_execution_completed", {
                "tool_call_id": "f1", "tool_name": "mcp", "status": "error",
                "result": "MCP server 'github' is failed: missing",
            })
            await pilot.pause(0.1)
            listing, failed = app.query(McpToolWidget)
            assert "MCP list" in _text(listing._tool_label)
            assert listing._result_summary() == "2 servers · calculator, github"
            assert failed.status == "failed"
            failed.collapsed = False
            await pilot.pause(0.1)
            assert "◇  MCP server 'github' is failed: missing" in _text(failed._body)

    asyncio.run(run())


def test_status_events_post_notices_once_per_change(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)

    def servers(*states: tuple[str, str, str]) -> dict:
        return {"servers": [
            {"name": name, "state": state, "error": error, "transport": "http", "tool_count": 3, "tools": []}
            for name, state, error in states
        ]}

    async def run() -> None:
        async with app.run_test(size=(110, 36)) as pilot:
            await pilot.pause()
            presenter = app._presenter
            assert presenter is not None
            presenter.handle("mcp_status", servers(("linear", "connecting", ""), ("gh", "connecting", "")))
            presenter.handle("mcp_status", servers(("linear", "needs_auth", "sign-in required"), ("gh", "connecting", "")))
            presenter.handle("mcp_status", servers(("linear", "needs_auth", "sign-in required"), ("gh", "failed", "HTTP 500")))
            presenter.handle("mcp_status", servers(("linear", "needs_auth", "sign-in required"), ("gh", "failed", "HTTP 500")))
            presenter.handle("mcp_status", servers(("linear", "connected", ""), ("gh", "failed", "HTTP 500")))
            await pilot.pause(0.1)
            notices = [notice.message_text for notice in app.query(Notice) if "MCP" in notice.message_text]
            assert notices == [
                "MCP · linear needs sign-in. Run /mcp and press l, or /mcp login linear.",
                "MCP · gh failed: HTTP 500",
                "MCP · linear connected · 3 tools",
            ]

    asyncio.run(run())


class RecordingMcp:
    def __init__(self, summaries: list[dict]) -> None:
        self._summaries = summaries
        self.actions: list[tuple[str, str]] = []
        self.started = False

    def start(self) -> None:
        self.started = True

    def summaries(self) -> list[dict]:
        return self._summaries

    def get(self, name: str) -> Any:
        if not any(item["name"] == name for item in self._summaries):
            return None
        transport = next(item["transport"] for item in self._summaries if item["name"] == name)
        return SimpleNamespace(config=SimpleNamespace(transport=transport))

    async def reconnect(self, name: str, *, interactive: bool = False) -> None:
        self.actions.append(("reconnect", name))

    async def login(self, name: str, *, timeout: float = 300.0) -> Any:
        self.actions.append(("login", name))
        return SimpleNamespace(state="connected", error="")

    def logout(self, name: str) -> bool:
        self.actions.append(("logout", name))
        return True

    async def aclose(self) -> None:
        return None


SUMMARIES = [
    {"name": "calculator", "transport": "stdio", "target": "python server.py", "state": "connected", "error": "",
     "server_name": "fixture", "server_version": "9.9.9", "tool_count": 2, "authorize_url": "",
     "tools": [{"name": "add", "description": "Add two integers.", "read_only": True, "destructive": None},
               {"name": "wipe", "description": "Delete everything.\nCareful.", "read_only": None, "destructive": True}]},
    {"name": "linear", "transport": "http", "target": "https://mcp.linear.app/mcp", "state": "needs_auth",
     "error": "sign-in required", "server_name": "", "server_version": "", "tool_count": 0, "tools": [], "authorize_url": ""},
]


def test_mcp_modal_lists_servers_updates_live_and_acts_on_the_selection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)
    manager = RecordingMcp([dict(item) for item in SUMMARIES])

    async def run() -> None:
        async with app.run_test(size=(110, 40)) as pilot:
            await pilot.pause()
            app._agent = SimpleNamespace(  # type: ignore[assignment]
                mcp=manager, start_mcp=manager.start, harness=SimpleNamespace(child_tasks={}),
            )
            await app._command_manager.run("/mcp")
            await pilot.pause(0.2)
            modal = app.screen
            assert isinstance(modal, McpModal) and manager.started
            text = "\n".join(str(static.render()) for static in modal.query("Static"))
            assert "1/2 connected · 1 need sign-in" in text
            assert "● calculator" in text and "CONNECTED · 2 TOOLS" in text
            assert "add · read-only — Add two integers." in text
            assert "wipe · destructive — Delete everything." in text
            assert "◐ linear" in text and "NEEDS SIGN-IN" in text and "Press l to sign in" in text
            _shot(app, "mcp-modal.svg")

            for key in ("r", "l", "down", "l", "x"):  # l on a stdio server is refused with a toast
                await pilot.press(key)
                await pilot.pause(0.15)
            assert manager.actions == [("reconnect", "calculator"), ("login", "linear"), ("logout", "linear"), ("reconnect", "linear")]

            # A status event re-renders the open modal and keeps the selection.
            updated = [dict(SUMMARIES[0]), {**SUMMARIES[1], "state": "connected", "error": "", "tool_count": 0}]
            app._presenter.handle("mcp_status", {"servers": updated})
            await pilot.pause(0.3)
            assert modal.selected_name == "linear"
            text = "\n".join(str(static.render()) for static in modal.query("Static"))
            assert "2/2 connected" in text and "NEEDS SIGN-IN" not in text
            assert modal.query_one("#mcp-card-linear").has_class("selected")
            await pilot.press("escape")
            await pilot.pause(0.1)
            assert not isinstance(app.screen, McpModal)
            app._agent = None

    asyncio.run(run())


def test_mcp_modal_without_servers_says_how_to_add_one(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=(110, 36)) as pilot:
            await pilot.pause()
            await app._command_manager.run("/mcp")
            await pilot.pause(0.2)
            from coding_agent.tui.base import EmptyState

            assert isinstance(app.screen, McpModal)
            (empty,) = app.screen.query(EmptyState)
            assert "No MCP servers configured" in _text(empty) and "symphony mcp add" in _text(empty)

    asyncio.run(run())


def test_mcp_is_a_listed_slash_command() -> None:
    from coding_agent.commands.catalog import command_matches

    assert [item.name for item in command_matches("/mc")] == ["mcp"]
