from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from coding_agent.commands.catalog import compaction_label, compaction_options, parse_compaction
from coding_agent.config.config import ensure_spawn_settings
from coding_agent.config.paths import spawn_settings_path
from coding_agent.protocols import commands
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.chrome import ComposerOverlay, StatusBar
from coding_agent.tui.screens.levels import CompactionPickerScreen, LevelSlider
from scripted_registry import ScriptedRegistry
from textual.pilot import Pilot

from coding_agent import CodingAgent
from coding_agent import agent as agent_module
from core_ai import list_models

MODEL = "openai:gpt-6.2-sol"


class Registry(ScriptedRegistry):
    def __init__(self) -> None:
        super().__init__({})

    def namespaces(self) -> tuple[str, ...]:
        return ("openai",)

    def models(self, provider: str | None = None):
        return list_models(provider)


@pytest.fixture
def run_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SYMPHONY_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path))
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    def build(**kwargs) -> CodingAgent:
        return CodingAgent(registry=Registry(), model_id=kwargs["model_id"], workspace=workspace,  # type: ignore[arg-type]
                           sink=kwargs["sink"], config=kwargs["config"], session_id=kwargs["session_id"])

    monkeypatch.setattr(agent_module, "build_agent", build)

    def run(body: Callable[[CodingAgentApp, Pilot], Awaitable[None]], *, model: str = MODEL,
            size: tuple[int, int] = (110, 30)) -> None:
        async def _run() -> None:
            app = CodingAgentApp(workspace=workspace, model_id=model, enable_learning=False)
            async with app.run_test(size=size) as pilot:
                await pilot.pause()
                await app.workers.wait_for_complete()
                await pilot.pause()
                await body(app, pilot)

        asyncio.run(_run())

    return run


def ratio(app: CodingAgentApp) -> float | None:
    assert app._agent is not None
    return app._agent.harness.state.context_compact_ratio


def saved(app: CodingAgentApp) -> float | None:
    return json.loads(spawn_settings_path(app.workspace).read_text())["harness"]["context_compact_ratio"]


@pytest.mark.parametrize(("text", "expected"), [("70", 0.7), ("70%", 0.7), (" 35% ", 0.35), ("default", 0.8),
                                                ("OFF", None)])
def test_thresholds_are_read_as_a_share_of_the_window(text: str, expected: float | None) -> None:
    assert parse_compaction(text) == expected


@pytest.mark.parametrize("text", ["", "5", "100", "lots", "7.5", "-20", "²"])
def test_unusable_thresholds_are_refused(text: str) -> None:
    with pytest.raises(ValueError, match="Unknown threshold"):
        parse_compaction(text)


def test_a_custom_saved_threshold_gets_its_own_stop() -> None:
    ids = [option.id for option in compaction_options(compaction_label(0.75), 200_000)]
    assert ids == ["20%", "30%", "40%", "50%", "60%", "70%", "75%", "80%", "90%", "off"]
    assert compaction_options("75%", 200_000)[6].description == "Compact at about 150k of 200k tokens"
    assert compaction_options("80%", 1_050_000)[1].description == "Compact at about 315k of 1.05M tokens"


def test_slider_sets_the_threshold_now_and_for_later_sessions(run_app) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        await app._run_slash_command("/autocompact")
        await pilot.pause()
        assert isinstance(app.screen, CompactionPickerScreen)
        assert app.screen.choice.id == "80%"
        await pilot.press("left", "left", "enter")
        await pilot.pause()
        assert ratio(app) == saved(app) == 0.6
        assert app._agent.harness.config.context_compact_ratio == 0.6
        assert "Auto-compact at 60% of the context window" in app.query_one(ComposerOverlay).title
        assert ensure_spawn_settings(app.workspace).harness.context_compact_ratio == 0.6

    run_app(body)


def test_escape_changes_nothing_and_d_returns_to_the_default(run_app) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        await app._run_slash_command("/autocompact 40")
        await app._run_slash_command("/autocompact")
        await pilot.pause()
        await pilot.press("right", "right", "escape")
        await pilot.pause()
        assert ratio(app) == 0.4
        await app._run_slash_command("/autocompact")
        await pilot.pause()
        await pilot.press("d", "enter")
        await pilot.pause()
        assert ratio(app) == saved(app) == 0.8

    run_app(body)


def test_off_turns_automatic_compaction_off(run_app) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        await app._run_slash_command("/autocompact")
        await pilot.pause()
        await pilot.press("9", "enter")
        await pilot.pause()
        assert ratio(app) is None and saved(app) is None
        assert not app._agent.harness.state.should_compact(10**9, 1_000)

    run_app(body)


def test_clicking_the_context_usage_opens_the_slider(run_app) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        footer = app.query_one(StatusBar)
        line = footer.render_line(0).text
        await pilot.click(StatusBar, offset=(footer.styles.gutter.left + line.index("context") + 2, 1))
        await pilot.pause()
        assert isinstance(app.screen, CompactionPickerScreen)
        slider = app.screen.query_one(LevelSlider)
        await pilot.click(LevelSlider, offset=(slider.cell(slider.content_size.width) * 3 + 3, 1))
        await pilot.pause()
        assert app.screen.choice.id == "50%"

    run_app(body)


def test_threshold_can_change_during_a_run_and_bad_values_are_explained(run_app) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        app._busy = True
        await app._run_slash_command("/autocompact 30")
        await pilot.pause()
        assert ratio(app) == 0.3
        assert "applies from the next model call" in app.query_one(ComposerOverlay).title
        app._busy = False
        await app._run_slash_command("/autocompact 300")
        assert ratio(app) == 0.3

    run_app(body)


def test_a_model_with_an_unknown_window_says_it_never_compacts(run_app) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        await app._run_slash_command("/autocompact")
        await pilot.pause()
        assert "never compacts on its own" in app.screen._subject

    run_app(body, model="local:unlisted")


def test_other_clients_can_set_it_too(tmp_path: Path) -> None:
    agent = CodingAgent(registry=Registry(), model_id="fake:m", workspace=tmp_path, tools=[])  # type: ignore[arg-type]

    assert asyncio.run(commands.execute(agent, "/autocompact")) == "Auto-compact: 80%."
    assert asyncio.run(commands.execute(agent, "/autocompact 55")) == "Auto-compact: 55%."
    assert agent.harness.state.context_compact_ratio == 0.55
    options = next(item for item in commands.catalog(tmp_path) if item["name"] == "autocompact")["options"]
    assert [option["value"] for option in options][-2:] == ["90%", "off"]
