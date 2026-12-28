from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

import pytest
from coding_agent.commands.catalog import SlashCommand
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.chrome.footer import QUESTION_HINT, ResponsiveFooter
from coding_agent.tui.composer import SlashMenu
from coding_agent.tui.events import UiRunState
from coding_agent.tui.screens.stats import render_heatmap
from coding_agent.tui.theme import SYMPHONY_COLORS
from coding_agent.tui.welcome import LOGO, Welcome
from rich.console import Console
from rich.text import Text


def _lines(renderable: object, width: int) -> list[str]:
    console = Console(width=width, color_system=None)
    return ["".join(s.text for s in line).rstrip() for line in console.render_lines(renderable, pad=False)]


@pytest.mark.parametrize(("width", "stacked"), [(40, True), (100, False)])
def test_menu_rows_stack_only_on_narrow_terminals(tmp_path: Path, width: int, stacked: bool) -> None:
    async def scenario() -> None:
        app = CodingAgentApp(workspace=tmp_path, enable_learning=False)
        async with app.run_test(size=(width, 30)) as pilot:
            menu = app.query_one("#slash-menu", SlashMenu)
            menu.set_commands((SlashCommand("model", "View or switch the active model", "[model]"),))
            await pilot.pause()
            lines = _lines(menu.get_option_at_index(0).prompt, width)
            assert ("View or" in lines[0]) is not stacked
            assert any("View or" in line for line in lines)
            assert app.screen.has_class("-narrow") is stacked

    asyncio.run(scenario())


def test_narrow_menu_describes_only_the_highlighted_choice(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = CodingAgentApp(workspace=tmp_path, enable_learning=False)
        async with app.run_test(size=(40, 30)) as pilot:
            menu = app.query_one("#slash-menu", SlashMenu)
            menu.set_commands((SlashCommand("model", "Switch the model"), SlashCommand("theme", "Pick a theme")))
            await pilot.pause()

            def prompts() -> list[str]:
                return ["\n".join(_lines(menu.get_option_at_index(i).prompt, 40)) for i in range(2)]

            first, second = prompts()
            assert "Switch the model" in first and "Pick a theme" not in second
            menu.move_selection(1)
            await pilot.pause()
            first, second = prompts()
            assert "Switch the model" not in first and "Pick a theme" in second
            assert menu.option_count == 2

    asyncio.run(scenario())


def test_menu_restacks_when_the_terminal_is_resized(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = CodingAgentApp(workspace=tmp_path, enable_learning=False)
        async with app.run_test(size=(100, 30)) as pilot:
            menu = app.query_one("#slash-menu", SlashMenu)
            menu.set_commands((SlashCommand("model", "View or switch the active model", "[model]"),))
            await pilot.pause()
            assert isinstance(menu.get_option_at_index(0).prompt, Text)
            await pilot.resize_terminal(40, 30)
            await pilot.pause()
            assert not isinstance(menu.get_option_at_index(0).prompt, Text)

    asyncio.run(scenario())


@pytest.mark.parametrize("width", [38, 40, 45])
def test_narrow_welcome_shortens_the_block_logo_to_sym(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, width: int
) -> None:
    async def scenario() -> None:
        app = CodingAgentApp(workspace=tmp_path, enable_learning=False)
        monkeypatch.setattr(app, "_start_agent", lambda: None)
        async with app.run_test(size=(width, 36)):
            welcome = app.query_one(Welcome)
            screen = "\n".join(_lines(welcome.render(), welcome.size.width))
            for row in LOGO:
                assert row[1:29].rstrip() in screen
                assert row[1:32].rstrip() not in screen

    asyncio.run(scenario())


def test_narrow_footer_keeps_context_beside_the_approval_hint() -> None:
    (line,) = _lines(ResponsiveFooter(state=UiRunState(), hint=QUESTION_HINT), 39)
    assert "context" in line
    assert "esc deny" in line


def test_narrow_heatmap_keeps_the_most_recent_weeks() -> None:
    stats = type("Stats", (), {"year": 2020, "daily_tokens": {date(2020, 12, 31): 10}})()
    lines, grid_width = render_heatmap(stats, width=30, colors=SYMPHONY_COLORS)
    assert grid_width <= 30
    assert "Dec" in lines[0].plain
    assert "Jan" not in lines[0].plain
    assert any("■" in line.plain for line in lines)
