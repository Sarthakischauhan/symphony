"""Regression tests for TUI modularization, lazy screen loading, and timer/memory cleanup."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

from coding_agent.tui.chrome.topbar import TopBar
from coding_agent.tui.events import EventPresenter
from coding_agent.tui.state import UiRunState
from coding_agent.tui.welcome import Welcome
from textual.app import App, ComposeResult


def test_tui_app_import_skips_lazy_screens_and_presenter() -> None:
    script = (
        "import sys, coding_agent.tui.app\n"
        "bad = [m for m in ("
        "'coding_agent.tui.events', "
        "'coding_agent.tui.screens.usage', "
        "'coding_agent.tui.screens.theme_picker', "
        "'coding_agent.tui.screens.subagent', "
        "'coding_agent.tui.widgets.mcp', "
        "'core_ai.quota', 'PIL', 'tree_sitter_bash', 'yaml', 'playwright'"
        ") if m in sys.modules]\n"
        "print(','.join(bad))\n"
    )
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True, timeout=60)
    assert done.stdout.strip() == ""


def test_modals_facade_loads_only_requested_screen() -> None:
    script = (
        "import sys\n"
        "from coding_agent.tui.screens.modals import ContextModal\n"
        "assert ContextModal.__name__ == 'ContextModal'\n"
        "bad = [m for m in ('coding_agent.tui.screens.usage', 'coding_agent.tui.screens.theme_picker', 'core_ai.quota') if m in sys.modules]\n"
        "print(','.join(bad))\n"
    )
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True, timeout=60)
    assert done.stdout.strip() == ""


def test_welcome_and_topbar_stop_timers_on_unmount(tmp_path: Path) -> None:
    class HarnessApp(App[None]):
        def compose(self) -> ComposeResult:
            yield TopBar(id="topbar", background_tasks=lambda: 0)
            yield Welcome(tmp_path)

    async def run() -> None:
        app = HarnessApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            topbar = app.query_one(TopBar)
            welcome = app.query_one(Welcome)
            assert topbar._branch_timer is not None
            assert welcome._tip_timer is not None
            topbar.set_context(tmp_path, "openai:gpt-4o")
            cached_ws = topbar._git_dir_workspace
            assert cached_ws == tmp_path
            welcome.display = False
            await pilot.pause()
        assert topbar._branch_timer is None
        assert topbar._dirty_timer is None
        assert topbar._tasks_timer is None
        assert welcome._tip_timer is None

    asyncio.run(run())


def test_event_presenter_bounds_state_and_clears_argument_chunks() -> None:
    class DummyView:
        def set_assistant(self, text: str, *, new: bool = False) -> None: ...
        def finish_assistant(self) -> None: ...
        def set_thinking(self, text: str) -> None: ...
        def set_working(self, detail: str = "") -> None: ...
        def set_churning(self, turn: int = 0) -> None: ...
        def set_reasoning(self, text: str, *, new: bool = False) -> None: ...
        def finish_reasoning(self) -> None: ...
        def finish_process(self, title: str, *, collapse: bool = True, verb: str = "", duration: str = "") -> None: ...
        def add_tool(self, call_id: str, name: str) -> None: ...
        def update_tool(self, call_id: str, **kwargs: object) -> None: ...
        def append_tool_output(self, call_id: str, chunk: str, stream: str = "stdout") -> None: ...
        def add_notice(self, text: str, tone: str = "info") -> None: ...
        def add_artifact(self, title: str, detail: str, path: Path) -> None: ...
        def remove_artifact(self, identifier: str) -> None: ...
        def mcp_status_changed(self, servers: list[dict[str, object]]) -> None: ...
        def add_update(self, text: str, hint: str = "", *, sticky: bool = False) -> None: ...
        def add_run_summary(self, summary: str, *, label: str = "summary so far", event_type: str = "run_summary") -> None: ...

    presenter = EventPresenter(state=UiRunState(), view=DummyView(), set_status=lambda _: None)  # type: ignore[arg-type]
    presenter.handle("run_started", {"run_id": "r1"})
    presenter.handle("tool_call_started", {"tool_call_id": "c1", "tool_name": "bash"})
    presenter.handle("tool_call_delta", {"tool_call_id": "c1", "delta": '{"command": "ls"}'})
    assert "c1" in presenter._tool_argument_chunks
    presenter.handle("run_completed", {"run_id": "r1", "output_text": "done"})
    assert presenter._tool_argument_chunks == {}
    assert presenter._tool_argument_tails == {}
    for index in range(300):
        presenter._completed_run_ids[f"run-{index}"] = None
    assert len(presenter._completed_run_ids) == 256
