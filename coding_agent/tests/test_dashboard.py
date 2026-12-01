"""The agent dashboard lists live processes in the subagent-list layout."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

from textual.app import App

from coding_agent.addons.persistence.active import ActiveSession
from coding_agent.resources.usage import AgentUsage
from coding_agent.tui.panels import AgentDashboard
from coding_agent.tui.theme import PaletteVariables
from core_harness import ChildTask


class Host(PaletteVariables, App[None]):
    def on_mount(self) -> None:
        self.push_screen(AgentDashboard())


def test_dashboard_lists_agents_and_closes(monkeypatch) -> None:
    monkeypatch.setattr(
        "coding_agent.tui.panels.list_active",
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
        "coding_agent.tui.panels.sample_usage",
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


def test_dashboard_lists_only_live_background_tasks(monkeypatch) -> None:
    monkeypatch.setattr("coding_agent.tui.panels.list_active", lambda: [])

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


def test_dashboard_lists_multiple_sessions_for_one_process(monkeypatch) -> None:
    monkeypatch.setattr("coding_agent.tui.panels.list_active", lambda: [
        ActiveSession("session-one", 4321, "tui", "/work/first"),
        ActiveSession("session-two", 4321, "tui", "/work/second"),
    ])
    monkeypatch.setattr("coding_agent.tui.panels.sample_usage", lambda pid, **_: (AgentUsage(pid, True), 1.0, 2.0))

    async def _run() -> None:
        app = Host()
        async with app.run_test() as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            options = app.screen.query_one("#agent-dashboard")
            assert options.option_count == 2
            assert "first" in options.get_option_at_index(0).prompt.plain
            assert "second" in options.get_option_at_index(1).prompt.plain

    asyncio.run(_run())


def test_slow_dashboard_refresh_is_not_starved(monkeypatch) -> None:
    entered = threading.Event()
    release = threading.Event()
    calls = []
    record = ActiveSession("session", 4321, "tui", "/large/workspace")
    monkeypatch.setattr("coding_agent.tui.panels.list_active", lambda: [record])

    def slow_sample(pid, **_kwargs):
        calls.append(pid)
        entered.set()
        assert release.wait(5)
        return AgentUsage(pid=pid, alive=True), 1.0, 2.0

    monkeypatch.setattr("coding_agent.tui.panels.sample_usage", slow_sample)

    async def _run() -> None:
        app = Host()
        try:
            async with app.run_test() as pilot:
                assert await asyncio.to_thread(entered.wait, 2)
                await pilot.pause(2.2)
                options = app.screen.query_one("#agent-dashboard")
                assert "Loading agents and background tasks" in str(options.get_option_at_index(0).prompt)
                assert options.get_option_at_index(0).disabled
                assert len(calls) == 1
                release.set()
                await pilot.pause(0.2)
                options = app.screen.query_one("#agent-dashboard")
                assert "workspace" in options.get_option_at_index(0).prompt.plain
        finally:
            release.set()

    asyncio.run(_run())


def test_stale_worker_cannot_overwrite_explicit_refresh(monkeypatch) -> None:
    from rich.text import Text

    entered = threading.Event()
    release = threading.Event()

    def collect(_dashboard):
        if threading.current_thread() is not threading.main_thread():
            entered.set()
            assert release.wait(5)
            return [(Text("stale"), "old")], {}
        return [(Text("fresh"), "new")], {}

    monkeypatch.setattr(AgentDashboard, "_collect_rows", collect)

    async def _run() -> None:
        app = Host()
        try:
            async with app.run_test() as pilot:
                assert await asyncio.to_thread(entered.wait, 2)
                app.screen.refresh_agents()
                release.set()
                await app.workers.wait_for_complete()
                await pilot.pause()
                options = app.screen.query_one("#agent-dashboard")
                assert options.get_option_at_index(0).prompt.plain == "fresh"
        finally:
            release.set()

    asyncio.run(_run())


def test_dashboard_empty_state(monkeypatch) -> None:
    monkeypatch.setattr("coding_agent.tui.panels.list_active", lambda: [])

    async def _run() -> None:
        app = Host()
        async with app.run_test() as pilot:
            await pilot.pause()
            rendered = str(app.screen.query_one("#agent-dashboard").get_option_at_index(0).prompt)
            assert "No agents are running." in rendered

    asyncio.run(_run())
