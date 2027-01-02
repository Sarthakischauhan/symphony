"""The TUI names the terminal tab, shows the session title, and restores it on exit."""

from __future__ import annotations

import asyncio
import base64
import json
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
from coding_agent.tui.chrome.title import (
    ITERM2_ICON_ASSET,
    cached_tab_icon,
    iterm2_icon_supported,
    profile_property_sequence,
)
from coding_agent.tui.runs import TurnSurface
from textual.drivers.headless_driver import HeadlessDriver

from coding_agent import cli


def test_terminal_title_sequences_are_the_xterm_ones() -> None:
    assert PUSH_TITLE == "\x1b[22;0t"
    assert SET_TITLE == "\x1b]0;🎼 Symphony\x07"
    assert POP_TITLE == "\x1b[23;0t"


def test_terminal_title_names_the_session_and_strips_control_characters() -> None:
    assert terminal_title("") == "🎼 Symphony"
    assert terminal_title("Fix parser\x1b]0;evil\x07\n") == "🎼 Fix parser]0;evil · Symphony"
    assert len(terminal_title("x" * 200)) <= len("🎼  · Symphony") + 80


def test_sound_sequences() -> None:
    assert sound_sequence("bell") == "\x07"
    assert sound_sequence("osc9") == "\x1b]9;Symphony needs attention\x07"
    assert sound_sequence("off") == ""


def test_iterm2_icon_supported_only_under_local_iterm2() -> None:
    assert iterm2_icon_supported({"TERM_PROGRAM": "iTerm.app"})
    assert iterm2_icon_supported({"LC_TERMINAL": "iTerm2"})
    assert not iterm2_icon_supported({"TERM_PROGRAM": "ghostty"})
    assert not iterm2_icon_supported({"TERM_PROGRAM": "iTerm.app", "TMUX": "/tmp/tmux"})
    assert not iterm2_icon_supported({"TERM_PROGRAM": "iTerm.app", "SSH_CONNECTION": "1 2 3 4"})
    assert not iterm2_icon_supported({"TERM_PROGRAM": "iTerm.app", "STY": "1234.pts"})


def _profile_props(sequence: str) -> dict[str, object]:
    body = sequence.removeprefix("\x1b]1337;SetProfileProperty=").removesuffix("\x07")
    return {
        key: json.loads(base64.b64decode(value))
        for key, _, value in (field.partition("=") for field in body.split(";"))
    }


def test_iterm2_profile_property_sequence_encodes_base64_json() -> None:
    sequence = profile_property_sequence([("Icon", 2), ("Custom Icon Path", "/tmp/icon.png")])
    assert _profile_props(sequence) == {"Icon": 2, "Custom Icon Path": "/tmp/icon.png"}


def test_cached_tab_icon_is_the_logo_png_under_symphony_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SYMPHONY_HOME", str(tmp_path / "home"))
    path = cached_tab_icon()
    assert path is not None
    assert ITERM2_ICON_ASSET.is_file()
    assert path.parent == (tmp_path / "home").resolve() / "cache"
    assert path.read_bytes() == ITERM2_ICON_ASSET.read_bytes()
    assert path.stat().st_mode & 0o777 == 0o600


def test_surface_sets_session_title_and_rings() -> None:
    surface = TerminalTitleSurface()
    surface.writes = []
    surface._driver = SimpleNamespace(write=surface.writes.append)

    surface.set_terminal_title("Fix parser")
    surface.ring("bell")
    surface.ring("osc9")

    assert surface.writes == [
        "\x1b]0;🎼 Fix parser · Symphony\x07",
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


def test_tui_sets_and_restores_a_custom_tab_icon_in_iterm2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for name in ("TMUX", "STY", "SSH_CONNECTION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TERM_PROGRAM", "iTerm.app")
    monkeypatch.setenv("LC_TERMINAL", "iTerm2")
    monkeypatch.setenv("SYMPHONY_HOME", str(tmp_path / "home"))
    written: list[str] = []
    monkeypatch.setattr(HeadlessDriver, "write", lambda self, data: written.append(data))
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("ctrl+q")
            await pilot.pause()

    asyncio.run(_run())

    profiles = [_profile_props(sequence) for sequence in written if "SetProfileProperty=" in sequence]
    assert any(profile["Icon"] == 2 for profile in profiles)
    custom = next(profile for profile in profiles if profile["Icon"] == 2)
    icon_path = Path(str(custom["Custom Icon Path"]))
    assert icon_path.is_file() and icon_path.read_bytes() == ITERM2_ICON_ASSET.read_bytes()
    assert profiles[-1] == {"Icon": 1}
    assert next(i for i, sequence in enumerate(written) if "SetProfileProperty=" in sequence) < written.index(POP_TITLE)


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

    assert "\x1b]0;🎼 Fix parser · Symphony\x07" in written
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
