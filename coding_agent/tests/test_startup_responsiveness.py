from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.history import HISTORY_EVENTS


def test_close_during_build_shuts_down_late_agent(tmp_path: Path):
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


@pytest.mark.during_startup
@pytest.mark.parametrize("case", ["send", "edit", "blur", "modal", "failure"])
def test_startup_submits_only_unchanged_draft_once(tmp_path, monkeypatch, case):
    from coding_agent.agent import CodingAgent
    from scripted_registry import ScriptedRegistry

    class Registry(ScriptedRegistry):
        def namespaces(self):
            return ("openai",)

    def build(**kwargs):
        if case == "failure":
            raise ValueError("offline")
        return CodingAgent(
            registry=Registry({}), model_id="openai:gpt-5.6-luna",
            workspace=tmp_path, config=kwargs["config"], sink=kwargs["sink"],
        )

    monkeypatch.setattr("coding_agent.agent.build_agent", build)

    async def run():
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
            prompt = app.query_one("#prompt")
            try:
                await pilot.press("h", "i", "enter", "enter")
                if case == "edit":
                    await pilot.press("x")
                elif case == "blur":
                    app.screen.set_focus(None)
                elif case == "modal":
                    await pilot.press("ctrl+g")
            finally:
                release.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert (app._agent is None) == (case == "failure")
            if case != "send":
                submit.assert_not_awaited()
                assert prompt.text == ("hix" if case == "edit" else "hi")
                if case in {"blur", "modal"}:
                    assert app.focused is not prompt
            else:
                submit.assert_awaited_once()
                assert submit.await_args.args[0].text == "hi"

    asyncio.run(run())
