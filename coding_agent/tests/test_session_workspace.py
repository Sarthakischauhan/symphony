"""A conversation retains the workspace in which it was created."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.tui.commands import resume_session


def test_workspace_is_recorded_once_and_legacy_sessions_have_no_workspace(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path / "sessions")
    one, two = tmp_path / "one", tmp_path / "two"
    assert store.session_workspace("legacy") == ""
    store.remember_workspace("chat", one)
    store.remember_workspace("chat", two)
    assert store.session_workspace("chat") == str(one.resolve())


def test_resume_switches_workspace_before_binding_agent(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path / "sessions")
    original = tmp_path / "original"
    original.mkdir()
    store.remember_workspace("chat", original)
    exits, claims, notices = [], [], []
    app = SimpleNamespace(
        _agent=SimpleNamespace(session_id="current", session_store=store),
        _busy=False, workspace=tmp_path, exit=exits.append,
        _claim_session=claims.append, add_notice=lambda *args: notices.append(args),
    )
    asyncio.run(resume_session(app, "chat"))
    assert claims == ["chat"]
    assert exits == [(original.resolve(), "chat")]
    assert app._agent.session_id == "current"
    original.rmdir()
    exits.clear()
    asyncio.run(resume_session(app, "chat"))
    assert not exits
    assert "no longer exists" in notices[-1][0]
