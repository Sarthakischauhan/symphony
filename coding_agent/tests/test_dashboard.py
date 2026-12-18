
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

from coding_agent.addons.persistence.active import ActiveSession
from coding_agent.resources.usage import AgentUsage
from coding_agent.tui.screens.dashboard import AgentDashboard
from coding_agent.tui.theme import PaletteVariables
from textual.app import App

from core_harness import ChildTask


class Host(PaletteVariables, App[None]):
    def on_mount(self) -> None:
        self.push_screen(AgentDashboard())


def test_dashboard_lists_agents_and_closes(monkeypatch) -> None:
    monkeypatch.setattr(
        "coding_agent.tui.screens.dashboard.list_active",
        lambda: [
            ActiveSession(
                session_id="abcdef123456",
                pid=4321,
                kind="tui",
                workspace="/work/symphony",
                model_id="openai:test",
            )
        ],
    )
    monkeypatch.setattr(
        "coding_agent.tui.screens.dashboard.sample_usage",
        lambda pid, **_kwargs: (
            AgentUsage(pid=pid, alive=True, cpu_percent=4, rss_bytes=1024, disk_bytes=2048),
            1.0,
            2.0,
        ),
    )

    async def _run() -> None:
        app = Host()
        async with app.run_test() as pilot:
            await pilot.pause()
            rendered = app.screen.query_one("#agent-dashboard").get_option_at_index(0).prompt.plain
            assert "symphony" in rendered
            assert "openai:test" in rendered
            assert "cpu" in rendered and "ram" in rendered and "disk" in rendered
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, AgentDashboard)

    asyncio.run(_run())


def test_dashboard_slow_worker_is_not_cancelled(monkeypatch) -> None:
    gate = threading.Event()
    started = threading.Event()
    calls = []

    def collect(self):
        calls.append(1)
        started.set()
        gate.wait(timeout=5)
        from rich.text import Text
        return [(Text("finished"), "finished")], {}

    monkeypatch.setattr(AgentDashboard, "_collect_rows", collect)

    async def _run() -> None:
        app = Host()
        try:
            async with app.run_test() as pilot:
                await asyncio.to_thread(started.wait, 2)
                options = app.screen.query_one("#agent-dashboard")
                assert "━" in options.get_option_at_index(0).prompt.plain
                await pilot.pause(1.2)
                assert len(calls) == 1
                gate.set()
                await pilot.pause(0.2)
                assert options.get_option_at_index(0).prompt.plain == "finished"
        finally:
            gate.set()

    asyncio.run(_run())


def test_dashboard_failure_retries(monkeypatch) -> None:
    calls = []

    def collect(self):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("failed")
        return [], {}

    monkeypatch.setattr(AgentDashboard, "_collect_rows", collect)

    async def _run() -> None:
        app = Host()
        async with app.run_test() as pilot:
            await pilot.pause(0.2)
            options = app.screen.query_one("#agent-dashboard")
            assert "Unable to load" in str(options.get_option_at_index(0).prompt)
            await pilot.pause(1.1)
            assert "No agents are running" in str(options.get_option_at_index(0).prompt)

    asyncio.run(_run())


def test_dashboard_lists_only_live_background_tasks(monkeypatch) -> None:
    monkeypatch.setattr("coding_agent.tui.screens.dashboard.list_active", lambda: [])

    async def _run() -> None:
        running = asyncio.create_task(asyncio.sleep(30))
        finished = asyncio.create_task(asyncio.sleep(0))
        await finished
        harness = SimpleNamespace(child_tasks={
            "job": ChildTask("job12345", "parent", "session", "bash:pytest -q", status="background", task=running),
            "agent": ChildTask("agent123", "parent", "session", "review"),
            "done": ChildTask("done1234", "parent", "session", "bash:done", status="background", task=finished),
        })
        app = Host()
        try:
            async with app.run_test() as pilot:
                await pilot.pause()
                app.screen.harness = harness
                app.screen.refresh_agents()
                options = app.screen.query_one("#agent-dashboard")
                assert options.option_count == 2
                assert "pytest -q" in options.get_option_at_index(0).prompt.plain
                assert "subagent" in options.get_option_at_index(1).prompt.plain
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)
                harness.child_tasks["agent"].status = "completed"
                app.screen.refresh_agents()
                assert "No agents are running" in str(options.get_option_at_index(0).prompt)
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)

    asyncio.run(_run())


def test_dashboard_empty_state(monkeypatch) -> None:
    monkeypatch.setattr("coding_agent.tui.screens.dashboard.list_active", lambda: [])

    async def _run() -> None:
        app = Host()
        async with app.run_test() as pilot:
            await pilot.pause()
            rendered = str(app.screen.query_one("#agent-dashboard").get_option_at_index(0).prompt)
            assert "No agents are running." in rendered

    asyncio.run(_run())
