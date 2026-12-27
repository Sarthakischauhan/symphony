from __future__ import annotations

import asyncio
import threading
from pathlib import Path

from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.history import HISTORY_EVENTS


def test_prompt_retains_input_while_starting_and_on_failure(tmp_path: Path, monkeypatch):
    app = CodingAgentApp(workspace=tmp_path)
    release = threading.Event()
    entered = threading.Event()

    def blocked():
        entered.set()
        assert release.wait(10)
        raise ValueError("offline")

    monkeypatch.setattr(app, "_build_agent", blocked)

    async def run():
        async with app.run_test() as pilot:
            try:
                assert await asyncio.to_thread(entered.wait, 3)
                assert app._startup is not None
                await pilot.press("h", "i", "enter")
                assert app.query_one("#prompt").text == "hi"
            finally:
                release.set()
            await app.workers.wait_for_complete()
            assert app._startup is None and app._agent is None
            assert app.query_one("#prompt").text == "hi"

    asyncio.run(run())


def test_close_during_build_shuts_down_late_agent(tmp_path: Path, monkeypatch):
    from unittest.mock import AsyncMock

    app = CodingAgentApp(workspace=tmp_path)
    agent = AsyncMock()

    async def run():
        app._startup = asyncio.create_task(asyncio.sleep(0, result=agent))
        await app.on_unmount()
        agent.shutdown.assert_awaited_once()
        agent.harness.inbox.close.assert_awaited_once()

    asyncio.run(run())


def test_history_filters_before_hydration_and_preserves_collected(tmp_path: Path, monkeypatch):
    from coding_agent.addons.persistence import jsonl

    store = JsonlPersistence(tmp_path)
    session = store._session("demo")
    session.dir.mkdir(exist_ok=True)
    session.events.append([
        {"type": "tool_execution_output", "payload": {"run_id": "r", "seq": 1}},
        {"type": "tool_call_started", "payload": {"run_id": "r", "seq": 2}},
        {"type": "collected", "payload": {"run_id": "r", "seq": 2}},
    ])
    seen = []

    def capture(payload, directory):
        seen.append(payload["seq"])
        return dict(payload)

    monkeypatch.setattr(jsonl, "hydrate", capture)
    rows = asyncio.run(store.load_events(session_id="demo", kinds=HISTORY_EVENTS))
    assert seen == [2]
    assert rows == [("tool_call_started", {"run_id": "r", "seq": 2, "collected": True})]
    assert len(asyncio.run(store.load_events(session_id="demo"))) == 2


def test_warm_session_identity_and_argv(tmp_path: Path):
    from coding_agent.commands.warm import warm_command

    project = tmp_path / "space ; literal"
    home = tmp_path / "user"
    command = warm_command(project, home)
    assert command[2] == warm_command(project / ".", home)[2]
    assert command[2] != warm_command(tmp_path, home)[2]
    assert command[2] != warm_command(project, home / "other")[2]
    assert command[-2:] == ["--workspace", str(project)]
    assert "-A" in command and "--" in command


def test_startup_submits_only_unchanged_draft_once(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from coding_agent.agent import CodingAgent
    from scripted_registry import ScriptedRegistry

    class Registry(ScriptedRegistry):
        def namespaces(self):
            return ("openai",)

    def build(**kwargs):
        return CodingAgent(
            registry=Registry({}), model_id="openai:gpt-5.6-luna",
            workspace=tmp_path, config=kwargs["config"], sink=kwargs["sink"],
        )

    monkeypatch.setattr("coding_agent.agent.build_agent", build)

    async def run(edit):
        app = CodingAgentApp(workspace=tmp_path)
        release = threading.Event()
        factory = app._build_agent
        submit = AsyncMock()

        def blocked():
            assert release.wait(10)
            return factory()

        monkeypatch.setattr(app, "_build_agent", blocked)
        monkeypatch.setattr(app, "_refresh_model_catalog", AsyncMock())
        monkeypatch.setattr(app, "_submit_turn", submit)
        async with app.run_test() as pilot:
            try:
                await pilot.press("h", "i", "enter", "enter")
                if edit:
                    await pilot.press("x")
            finally:
                release.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app._agent is not None
            if edit:
                submit.assert_not_awaited()
                assert app.query_one("#prompt").text == "hix"
            else:
                submit.assert_awaited_once()
                assert submit.await_args.args[0].text == "hi"

    asyncio.run(run(False))
    asyncio.run(run(True))
