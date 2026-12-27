from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from coding_agent.commands.catalog import effort_label, effort_options_for_model, supported_effort
from coding_agent.config.config import ensure_spawn_settings
from coding_agent.tui import commands as tui_commands
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.chrome import ComposerOverlay, TopBar, cache_hit_percent
from coding_agent.tui.commands import reload_project, resume_session
from coding_agent.tui.screens.effort import EffortPickerScreen, EffortSlider
from coding_agent.tui.subagents import SubagentRecord, SubagentScreen
from rich.console import Console
from scripted_registry import ScriptedRegistry
from textual.pilot import Pilot

from coding_agent import CodingAgent
from coding_agent import agent as agent_module
from core_ai import list_models

MODEL = "openai:gpt-6.2-sol"
NARROW_MODEL = "openai:gpt-5.5-pro"
PLAIN_MODEL = "openai:gpt-image-2"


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
        return CodingAgent(
            registry=Registry(), model_id=kwargs["model_id"], workspace=workspace,
            sink=kwargs["sink"], config=kwargs["config"], session_id=kwargs["session_id"],
        )

    monkeypatch.setattr(agent_module, "build_agent", build)
    monkeypatch.setattr(tui_commands, "build_agent", build)

    def run(
        body: Callable[[CodingAgentApp, Pilot], Awaitable[None]],
        *,
        model: str = MODEL,
        size: tuple[int, int] = (100, 30),
        session_id: str | None = None,
    ) -> None:
        async def _run() -> None:
            app = CodingAgentApp(
                workspace=workspace, model_id=model, enable_learning=False, session_id=session_id
            )
            async with app.run_test(size=size) as pilot:
                await pilot.pause()
                await app.workers.wait_for_complete()
                await pilot.pause()
                await body(app, pilot)

        asyncio.run(_run())

    return run


def topbar(app: CodingAgentApp) -> str:
    console = Console(width=app.query_one(TopBar).content_size.width, color_system=None)
    with console.capture() as capture:
        console.print(app.query_one(TopBar).content)
    return capture.get().rstrip()


def effort(app: CodingAgentApp) -> str | None:
    assert app._agent is not None
    return app._agent.harness.reasoning_effort


@pytest.mark.parametrize(
    ("model", "wanted", "kept", "label"),
    [
        (MODEL, "max", "max", "max"),
        (NARROW_MODEL, "max", None, "default"),
        (MODEL, "default", None, "default"),
        (MODEL, "turbo", None, "default"),
        (PLAIN_MODEL, "high", None, ""),
        ("local:unlisted", "high", "high", ""),
    ],
)
def test_effort_is_kept_only_where_the_model_accepts_it(
    model: str, wanted: str, kept: str | None, label: str
) -> None:
    assert supported_effort(model, wanted) == kept
    assert effort_label(model, wanted) == label


def test_every_level_a_catalog_model_advertises_can_be_picked() -> None:
    for model in list_models():
        advertised = {"none" if level == "off" else level for level, value in model.thinking_level_map if value}
        offered = {option.id for option in effort_options_for_model(model.full_id)} - {"default"}
        assert offered == advertised, model.full_id


def test_shortcut_opens_the_slider_and_enter_applies_it_to_the_top_bar(run_app) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        assert topbar(app).endswith("gpt-6.2-sol · default")
        await pilot.press("ctrl+t")
        assert isinstance(app.screen, EffortPickerScreen)
        assert app.screen.choice.id == "default"
        await pilot.press("right")
        assert app.screen.choice.id == "high"
        await pilot.press("right", "right", "right", "right")
        assert app.screen.choice.id == "max"
        await pilot.press("left", "enter")
        await pilot.pause()
        assert effort(app) == "xhigh"
        assert topbar(app).endswith("gpt-6.2-sol · xhigh")

    run_app(body)


def test_escape_leaves_the_effort_alone(run_app) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        await app._run_slash_command("/effort low")
        await pilot.press("ctrl+t", "right", "right", "escape")
        await pilot.pause()
        assert not isinstance(app.screen, EffortPickerScreen)
        assert effort(app) == "low"

    run_app(body)


def test_repeated_shortcut_wraps_and_d_returns_to_the_model_default(run_app) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        await app._run_slash_command("/effort max")
        await app._run_slash_command("/effort")
        await pilot.pause()
        assert isinstance(app.screen, EffortPickerScreen)
        await pilot.press("ctrl+t")
        assert app.screen.choice.id == "low"
        await pilot.press("3")
        assert app.screen.choice.id == "high"
        await pilot.press("d", "enter")
        await pilot.pause()
        assert effort(app) is None

    run_app(body)


def test_clicking_the_label_opens_the_slider_and_clicking_a_level_selects_it(run_app) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        bar = app.query_one(TopBar)
        await pilot.click(TopBar, offset=(bar.styles.padding.left + bar.content_size.width - 2, 0))
        await pilot.pause()
        assert isinstance(app.screen, EffortPickerScreen)
        slider = app.screen.query_one(EffortSlider)
        await pilot.click(EffortSlider, offset=(slider.cell(slider.content_size.width) * 2 + 3, 1))
        await pilot.pause()
        assert app.screen.choice.id == "high"
        await pilot.press("escape")
        await pilot.pause()
        await pilot.click(TopBar, offset=(bar.styles.padding.left + bar.content_size.width - 14, 0))
        await pilot.pause()
        assert app.query_one("#prompt").value == "/model "

    run_app(body)


def test_effort_can_change_while_a_run_is_active(run_app) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        app._busy = True
        await app._run_slash_command("/effort high")
        await pilot.pause()
        assert effort(app) == "high"
        assert "applies from the next model call" in app.query_one(ComposerOverlay).title
        app._busy = False

    run_app(body)


def test_switching_models_clears_cache_until_selected_model_reports_usage(run_app) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        state = app._ui_state
        state.record_cache({"model_id": MODEL, "prompt_tokens": 100, "cache_read_tokens": 75})
        assert cache_hit_percent(state.metrics) == 75
        await app._run_slash_command(f"/model {MODEL}")
        assert cache_hit_percent(state.metrics) == 75
        await app._run_slash_command(f"/model {NARROW_MODEL}")
        assert cache_hit_percent(state.metrics) is None
        state.record_cache({"model_id": MODEL, "prompt_tokens": 100, "cache_read_tokens": 75})
        assert cache_hit_percent(state.metrics) is None
        state.record_cache({"model_id": NARROW_MODEL, "prompt_tokens": 100, "cache_read_tokens": 0})
        assert cache_hit_percent(state.metrics) == 0
        await app._run_slash_command(f"/model {MODEL}")
        assert cache_hit_percent(state.metrics) is None

    run_app(body)


def test_switching_models_drops_a_level_the_new_model_lacks(run_app) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        await app._run_slash_command("/effort high")
        await app._run_slash_command(f"/model {NARROW_MODEL}")
        assert effort(app) == "high"
        await app._run_slash_command(f"/model {MODEL}")
        await app._run_slash_command("/effort max")
        await app._run_slash_command(f"/model {NARROW_MODEL}")
        assert effort(app) is None
        assert topbar(app).endswith("gpt-5.5-pro · default")
        assert "effort reset to default" in app.query_one(ComposerOverlay).title

    run_app(body)


@pytest.mark.parametrize("model", [NARROW_MODEL, PLAIN_MODEL])
def test_an_effort_dropped_by_a_model_switch_stays_dropped_on_resume(run_app, model: str) -> None:
    session = "33333333-3333-4333-8333-333333333333"

    async def drop(app: CodingAgentApp, pilot: Pilot) -> None:
        await app._run_slash_command("/effort max")
        await app._run_slash_command(f"/model {model}")
        await app._run_slash_command(f"/model {MODEL}")
        assert effort(app) is None

    async def resumed(app: CodingAgentApp, pilot: Pilot) -> None:
        assert effort(app) is None

    run_app(drop, session_id=session)
    run_app(resumed, session_id=session)


@pytest.mark.parametrize("from_right", [2, 14], ids=["effort", "model"])
def test_a_subagent_top_bar_does_not_change_the_parent(run_app, from_right: int) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        record = SubagentRecord(
            agent_id="child", parent_id=app._agent.harness.agent_id, label="Auth", prompt="Check", model_id=MODEL,
            config={"reasoning_effort": "high"},
        )
        app._subagents["child"] = record
        screen = SubagentScreen(
            record, app.workspace, background_tasks=app.background_task_count, subagents=app._subagents
        )
        await app.push_screen(screen)
        await pilot.pause()
        bar = screen.query_one(TopBar)
        bar.set_context(app.workspace, MODEL, effort="high")
        await pilot.click(TopBar, offset=(bar.styles.padding.left + bar.content_size.width - from_right, 0))
        await pilot.pause()
        assert app.screen is screen
        assert screen.query_one("#prompt").value == ""
        assert app.screen_stack[0].query_one("#prompt").value == ""

    run_app(body)


def test_a_new_launch_starts_with_the_last_effort(run_app, tmp_path: Path) -> None:
    async def choose(app: CodingAgentApp, pilot: Pilot) -> None:
        await app._run_slash_command("/effort xhigh")

    async def relaunched(app: CodingAgentApp, pilot: Pilot) -> None:
        assert effort(app) == "xhigh"
        assert topbar(app).endswith("· xhigh")

    run_app(choose)
    assert ensure_spawn_settings(tmp_path / "workspace").last_effort == "xhigh"
    run_app(relaunched)


def test_a_resumed_session_keeps_its_own_effort(run_app) -> None:
    session = "11111111-1111-4111-8111-111111111111"

    async def choose(app: CodingAgentApp, pilot: Pilot) -> None:
        await app._run_slash_command("/effort low")
        state = app._agent.persistence.session_dir(session) / "state.json"
        assert json.loads(state.read_text())["effort"] == "low"

    async def elsewhere(app: CodingAgentApp, pilot: Pilot) -> None:
        await app._run_slash_command("/effort max")

    async def resumed(app: CodingAgentApp, pilot: Pilot) -> None:
        assert effort(app) == "low"

    run_app(choose, session_id=session)
    run_app(elsewhere)
    run_app(resumed, session_id=session)


def test_opening_another_conversation_restores_its_effort(run_app) -> None:
    session = "22222222-2222-4222-8222-222222222222"

    async def choose(app: CodingAgentApp, pilot: Pilot) -> None:
        await app._run_slash_command("/effort low")

    async def switch(app: CodingAgentApp, pilot: Pilot) -> None:
        await app._run_slash_command("/effort max")
        await resume_session(app, session)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert effort(app) == "low"
        assert topbar(app).endswith("· low")

    run_app(choose, session_id=session)
    run_app(switch)


def test_signing_in_from_offline_uses_the_last_effort(run_app) -> None:
    async def choose(app: CodingAgentApp, pilot: Pilot) -> None:
        await app._run_slash_command("/effort xhigh")

    async def sign_in(app: CodingAgentApp, pilot: Pilot) -> None:
        app._agent = None
        await reload_project(app)
        await pilot.pause()
        assert effort(app) == "xhigh"
        assert topbar(app).endswith("· xhigh")

    run_app(choose)
    run_app(sign_in)


def test_models_without_effort_show_no_label_and_no_slider(run_app) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        assert topbar(app).endswith("gpt-image-2")
        await pilot.press("ctrl+t")
        await pilot.pause()
        assert not isinstance(app.screen, EffortPickerScreen)
        assert any("does not support effort" in str(notice.render()) for notice in app.query(".notice"))

    run_app(body, model=PLAIN_MODEL)


def test_narrow_terminals_hide_the_label_and_keep_every_level_on_screen(run_app) -> None:
    async def body(app: CodingAgentApp, pilot: Pilot) -> None:
        assert "default" not in topbar(app)
        await pilot.press("ctrl+t")
        await pilot.pause()
        slider = app.screen.query_one(EffortSlider)
        width = slider.content_size.width
        assert all(len(line) <= width for line in slider.track(width).plain.splitlines())

    run_app(body, size=(40, 24))
