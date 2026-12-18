"""``CodingAgent`` owns switching sessions and reading a session's saved cost."""

from __future__ import annotations

import asyncio
from pathlib import Path

from scripted_registry import ScriptedRegistry

from coding_agent import CodingAgent


def _agent(workspace: Path, **kwargs: object) -> CodingAgent:
    return CodingAgent(registry=ScriptedRegistry({}), model_id="fake:test", workspace=workspace, **kwargs)  # type: ignore[arg-type]


def test_bind_session_moves_the_agent_harness_and_learning_store(tmp_path: Path) -> None:
    agent = _agent(tmp_path)
    agent.bind_session("next-session")
    assert agent.session_id == agent.harness.session_id == agent.learning_store.session_id == "next-session"
    assert agent.learning_store.session_dir == agent.persistence.session_dir("next-session").resolve()


def test_session_costs_reads_what_the_store_saved(tmp_path: Path) -> None:
    agent = _agent(tmp_path)
    assert agent.session_costs("s1") == {}
    agent.persistence.record_message_cost("s1", "openai:gpt-6-luna", 0.25)
    assert agent.session_costs("s1") == {"openai:gpt-6-luna": 0.25}
    assert agent.session_costs("other") == {}


class _InMemory:
    """A persistence that keeps nothing on disk."""

    async def load_resume(self, *, session_id: str):
        return [], []


def test_a_store_that_is_not_on_disk_has_no_cost_and_keeps_the_learning_directory(tmp_path: Path) -> None:
    agent = _agent(tmp_path)
    agent.persistence = _InMemory()  # type: ignore[assignment]
    before = agent.learning_store.session_dir
    assert agent.session_costs("s1") == {}
    agent.bind_session("s2")
    assert agent.session_id == agent.learning_store.session_id == "s2"
    assert agent.learning_store.session_dir == before


def test_fork_switches_the_tui_into_the_copied_session(tmp_path: Path) -> None:
    from coding_agent.tui.app import CodingAgentApp
    from core_ai.types import Message

    from core_harness import Checkpoint

    app = CodingAgentApp(workspace=tmp_path)
    agent = _agent(tmp_path)
    store = agent.persistence
    store.client = "tui"
    source = agent.session_id

    async def seed() -> None:
        history = [Message(role="user", content="original task"), Message(role="assistant", content="done")]
        await store.save_conversation(session_id=source, messages=history)
        await store.save_checkpoint(checkpoint=Checkpoint(session_id=source, turn=1, status="completed", metadata={"goal": "original task"}))
        await store.save_conversation(session_id=source, messages=[*history, Message(role="user", content="still going")])
        await store.save_checkpoint(checkpoint=Checkpoint(session_id=source, turn=2, status="running"))

    async def _run() -> str:
        await seed()
        async with app.run_test(size=(100, 24)) as pilot:
            await pilot.pause()
            app._agent = agent
            app.session_id = source
            await app._run_slash_command("/fork")
            await pilot.pause()
            forked = app.session_id
            assert forked != source
            app._agent = None
        assert (await store.load_conversation(session_id=forked))[-1].content == "done"
        assert (await store.load_conversation(session_id=source))[-1].content == "still going"
        return forked

    asyncio.run(_run())


def test_new_binds_the_real_agent_and_registers_the_session(tmp_path: Path) -> None:
    from coding_agent.tui.app import CodingAgentApp

    app = CodingAgentApp(workspace=tmp_path)
    agent = _agent(tmp_path)
    old = agent.session_id

    async def _run() -> None:
        async with app.run_test(size=(100, 20)) as pilot:
            await pilot.pause()
            app._agent = agent
            await app._run_slash_command("/new")
            await pilot.pause()
            app._agent = None

    asyncio.run(_run())
    assert agent.session_id != old and app.session_id == agent.session_id
    assert agent.harness.session_id == agent.learning_store.session_id == agent.session_id
    assert agent.learning_store.session_dir == agent.persistence.session_dir(agent.session_id).resolve()
