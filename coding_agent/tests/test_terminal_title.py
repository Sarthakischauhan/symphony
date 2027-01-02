"""The TUI names the terminal tab, shows the session title, and restores it on exit."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from coding_agent.config.config import NotificationsConfig
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.chrome import (
    POP_TITLE,
    PUSH_TITLE,
    SET_TITLE,
    TerminalTitleSurface,
    sound_sequence,
    terminal_title,
)
from coding_agent.tui.runs import TurnSurface
from textual.drivers.headless_driver import HeadlessDriver

from coding_agent import cli


def test_terminal_title_sequences_are_the_xterm_ones() -> None:
    assert PUSH_TITLE == "\x1b[22;0t"
    assert SET_TITLE == "\x1b]0;♪ Symphony\x07"
    assert POP_TITLE == "\x1b[23;0t"


def test_terminal_title_names_the_session_and_strips_control_characters() -> None:
    assert terminal_title("") == "♪ Symphony"
    assert terminal_title("Fix parser\x1b]0;evil\x07\n") == "♪ Fix parser]0;evil · Symphony"
    assert len(terminal_title("x" * 200)) <= len("♪  · Symphony") + 80


def test_sound_sequences() -> None:
    assert sound_sequence("bell") == "\x07"
    assert sound_sequence("osc9") == "\x1b]9;Symphony needs attention\x07"
    assert sound_sequence("off") == ""


def test_surface_sets_session_title_and_rings() -> None:
    surface = TerminalTitleSurface()
    surface.writes = []
    surface._driver = SimpleNamespace(write=surface.writes.append)

    surface.set_terminal_title("Fix parser")
    surface.ring("bell")
    surface.ring("osc9")

    assert surface.writes == [
        "\x1b]0;♪ Fix parser · Symphony\x07",
        "\x07",
        "\x1b]9;Symphony needs attention\x07",
    ]


def test_notifications_follow_config() -> None:
    class Notifier(TurnSurface):
        def __init__(self, notifications):
            self.config = SimpleNamespace(notifications=notifications)
            self.rung = []

        def ring(self, sound: str) -> None:
            self.rung.append(sound)

    both = Notifier(NotificationsConfig(sound="bell"))
    both._notify(turn_end=True)
    both._notify(approval=True)
    assert both.rung == ["bell", "bell"]

    off = Notifier(NotificationsConfig(sound="off"))
    off._notify(turn_end=True)
    off._notify(approval=True)
    assert off.rung == []

    quiet = Notifier(NotificationsConfig(sound="osc9", on_turn_end=False))
    quiet._notify(turn_end=True)
    quiet._notify(approval=True)
    assert quiet.rung == ["osc9"]


def test_session_title_event_updates_window_title_for_the_current_session() -> None:
    class Surface:
        _agent = SimpleNamespace(session_id="s1")
        _thread_options = ("cached",)
        title = ""

        def set_terminal_title(self, title: str) -> None:
            self.title = title

    surface = Surface()
    TurnSurface._apply_session_title(surface, {"session_id": "s2", "title": "Other"})
    assert surface.title == "" and surface._thread_options == ("cached",)

    TurnSurface._apply_session_title(surface, {"session_id": "s1", "title": "Fix parser"})
    assert surface.title == "Fix parser" and surface._thread_options is None


def test_tui_pushes_and_sets_title_on_mount_and_pops_on_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    written: list[str] = []
    monkeypatch.setattr(HeadlessDriver, "write", lambda self, data: written.append(data))
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            assert PUSH_TITLE + SET_TITLE in written
            assert POP_TITLE not in written
            await pilot.press("ctrl+q")
            await pilot.pause()

    asyncio.run(_run())

    assert written.index(PUSH_TITLE + SET_TITLE) < written.index(POP_TITLE)
    assert written.count(PUSH_TITLE + SET_TITLE) == 1
    assert written.count(POP_TITLE) == 1


def test_tui_rings_and_shows_the_generated_session_title(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    written: list[str] = []
    monkeypatch.setattr(HeadlessDriver, "write", lambda self, data: written.append(data))
    from coding_agent.tui.events import HarnessEvent

    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async def close() -> None:
            return None

        async with app.run_test() as pilot:
            await pilot.pause()
            app._agent = SimpleNamespace(
                session_id="s1", session_store=None,
                harness=SimpleNamespace(child_tasks={}, inbox=SimpleNamespace(close=close)),
            )
            app.on_harness_event(HarnessEvent("session_title", {"session_id": "s1", "title": "Fix parser"}))
            app.on_harness_event(HarnessEvent("run_completed", {"run_id": "r1", "session_id": "s1"}))
            app._agent = None
            await pilot.pause()

    asyncio.run(_run())

    assert "\x1b]0;♪ Fix parser · Symphony\x07" in written
    assert "\x07" in written


def test_cli_entry_names_the_process_symphony(monkeypatch: pytest.MonkeyPatch) -> None:
    titles: list[str] = []
    monkeypatch.setattr("setproctitle.setproctitle", titles.append)
    monkeypatch.setattr(cli.sys, "argv", ["symphony", "themes", "--help"])

    with pytest.raises(SystemExit):
        cli.main()

    assert titles == ["symphony"]


@pytest.mark.parametrize("flag", ["--version", "--help"])
def test_version_and_help_print_without_naming_the_process(
    flag: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    titles: list[str] = []
    monkeypatch.setattr("setproctitle.setproctitle", titles.append)
    monkeypatch.setattr(cli.sys, "argv", ["symphony", flag])

    cli.main()

    assert titles == []
    assert capsys.readouterr().out.startswith("symphony " if flag == "--version" else "usage: symphony")
