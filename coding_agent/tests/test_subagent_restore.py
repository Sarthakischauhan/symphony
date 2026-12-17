"""A resumed session reopens its children from the store, read-only until forked."""

import asyncio
from pathlib import Path
from fake_inbox import FakeInbox
from types import SimpleNamespace

from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.child_threads import ChildThreads
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.transcript import AssistantMessage


async def _no_children() -> None:
    return None


class _RestoredAgent(ChildThreads):
    """The parts of an agent a resumed child screen reads, over a real store."""

    def __init__(self, store: JsonlPersistence) -> None:
        self.persistence = self.session_store = store
        self.session_id = "parent-session"
        self.harness = SimpleNamespace(child_tasks={}, shutdown_children=_no_children, inbox=FakeInbox())
        self.shutdown = _no_children


def test_child_journal_reopens_after_restart(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    root = tmp_path / "sessions"

    async def run() -> None:
        store = JsonlPersistence(root)
        await store.append_event(event_type="agent_spawned", payload={
            "agent_id": "parent", "child_id": "child", "session_id": "parent-session",
            "child_session_id": "child-session", "run_id": "parent-run", "seq": 1,
            "label": "Saved child", "prompt": "Saved task",
        })
        await store.append_event(event_type="run_started", payload={
            "model_id": "fake:child", "agent_id": "child", "parent_id": "parent",
            "session_id": "child-session", "run_id": "child-run", "seq": 1,
        })
        await store.append_event(event_type="run_completed", payload={
            "output_text": "Partial answer", "agent_id": "child", "parent_id": "parent",
            "session_id": "child-session", "run_id": "child-run", "seq": 2,
        })
        app = CodingAgentApp(workspace=tmp_path)
        async with app.run_test() as pilot:
            await pilot.pause()  # Let the app's deferred agent startup finish.
            app._agent = _RestoredAgent(JsonlPersistence(root))
            await app.restore_subagents()
            record = app._subagents["child"]
            assert record.status == "interrupted"
            app.open_subagent(record)
            await pilot.pause()
            assert app.screen.query_one(AssistantMessage).message_text == "Partial answer"
            assert app.screen._ui_state.phase == "idle"
            # The stored child has no saved turn: no reply, no fork, only its status.
            assert not app.screen.query_one("#composer").display
            assert str(app.screen.query_one("#child-back").render()) == "Interrupted · Esc back"

    asyncio.run(run())
