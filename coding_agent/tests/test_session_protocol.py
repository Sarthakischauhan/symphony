"""Slash commands use session artifacts while retaining backend compatibility."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.protocols import commands

SESSION_ID = "0876c78a-9f47-4bd5-a495-a8e912c3757c"


def make_agent(workspace, persistence=None, session_id=SESSION_ID):
    agent = SimpleNamespace(
        workspace=workspace,
        session_id=session_id,
        persistence=persistence,
        harness=SimpleNamespace(reasoning_effort=None),
    )
    return agent


@pytest.mark.parametrize("session_id", [SESSION_ID, "session-test"])
def test_state_is_saved_and_loaded_within_session_bundle(tmp_path, monkeypatch, session_id):
    home = tmp_path / "home"
    monkeypatch.setattr(commands, "symphony_dir", lambda: home)
    persistence = JsonlPersistence(tmp_path / "sessions")
    agent = make_agent(tmp_path, persistence, session_id)

    assert asyncio.run(commands.execute(agent, "/effort high")) == "Reasoning effort: high."
    state = persistence.session_dir(session_id) / "state.json"
    assert json.loads(state.read_text()) == {"effort": "high"}
    assert not (home / "protocols").exists()

    resumed = make_agent(tmp_path, persistence, session_id)
    commands.load_state(resumed)
    assert resumed.harness.reasoning_effort == "high"


def test_session_command_delegates_to_report(tmp_path, monkeypatch):
    from coding_agent.addons.persistence import presentation

    report = AsyncMock(return_value="Session archive report")
    monkeypatch.setattr(presentation, "session_report", report)
    agent = make_agent(tmp_path)

    assert asyncio.run(commands.execute(agent, "/session")) == "Session archive report"
    report.assert_awaited_once_with(agent)


def test_learning_command_uses_agent_store_including_mock(tmp_path, monkeypatch):
    from coding_agent.addons.learning import store

    fallback = Mock(side_effect=AssertionError("must not create a workspace store"))
    monkeypatch.setattr(store, "LearningStore", fallback)
    agent = make_agent(tmp_path)
    agent.learning_store = Mock()
    agent.learning_store.to_markdown.return_value = "Session lessons"

    assert asyncio.run(commands.execute(agent, "/learning")) == "Session lessons"
    agent.learning_store.to_markdown.assert_called_once_with()
    fallback.assert_not_called()


@pytest.mark.parametrize("has_attribute", [False, True])
def test_learning_command_falls_back_for_lightweight_agents(tmp_path, monkeypatch, has_attribute):
    from coding_agent.addons.learning import store

    fallback_store = Mock()
    fallback_store.to_markdown.return_value = "Workspace lessons"
    fallback = Mock(return_value=fallback_store)
    monkeypatch.setattr(store, "LearningStore", fallback)
    agent = make_agent(tmp_path)
    if has_attribute:
        agent.learning_store = None

    assert asyncio.run(commands.execute(agent, "/learning")) == "Workspace lessons"
    fallback.assert_called_once_with(tmp_path)
    fallback_store.to_markdown.assert_called_once_with()


@pytest.mark.parametrize("command", ["/plan", "/plans", "/mode plan"])
def test_removed_commands_are_unknown(tmp_path, command):
    agent = make_agent(tmp_path)
    agent.user_addons = SimpleNamespace(run_command=AsyncMock(return_value=None))
    with pytest.raises(ValueError, match="Unknown command"):
        asyncio.run(commands.execute(agent, command))
