"""The agent decides whether a subagent takes a reply or a fork; clients only render it."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from gated_child import GatedChildRegistry, gated_agent, spawn_child

from coding_agent.child_threads import ChildFinished, ChildRunning, UnknownChild


async def _finish(agent, registry: GatedChildRegistry, child_id: str) -> None:
    registry.release.set()
    while (await agent.child_thread(child_id)).can_reply:
        await asyncio.sleep(0.01)
    await agent.harness.shutdown_children()


def test_running_child_takes_replies_and_refuses_a_fork(tmp_path: Path) -> None:
    async def run() -> None:
        registry = GatedChildRegistry()
        agent = gated_agent(tmp_path, registry)
        child_id = await spawn_child(agent, registry)
        thread = await agent.child_thread(child_id)
        assert (thread.status, thread.can_reply, thread.can_fork) == ("running", True, False)
        assert thread.label == "Inspector"
        assert await agent.child_threads() == [thread]
        await agent.message_child(child_id, "Focus on tests")
        child = agent.harness.child_tasks[child_id].child
        assert child.drain_user_inputs() == ["Focus on tests"]
        with pytest.raises(ChildRunning):
            await agent.fork_child(child_id)
        with pytest.raises(ValueError):
            await agent.message_child(child_id, "")
        await _finish(agent, registry, child_id)

    asyncio.run(run())


def test_finished_child_is_forked_never_restarted(tmp_path: Path) -> None:
    async def run() -> None:
        registry = GatedChildRegistry()
        agent = gated_agent(tmp_path, registry)
        child_id = await spawn_child(agent, registry)
        await _finish(agent, registry, child_id)
        thread = await agent.child_thread(child_id)
        assert (thread.status, thread.can_reply, thread.can_fork) == ("completed", False, True)
        task = agent.harness.child_tasks[child_id].task
        calls = registry.child_calls
        with pytest.raises(ChildFinished):
            await agent.message_child(child_id, "One more thing")
        await asyncio.sleep(0.05)
        assert agent.harness.child_tasks[child_id].task is task
        assert registry.child_calls == calls
        assert (await agent.child_thread(child_id)).status == "completed"

        new_id, checkpoint = await agent.fork_child(child_id)
        assert checkpoint == 1
        store = agent.session_store
        assert store is not None
        assert new_id in [summary.session_id for summary in await store.list_sessions()]
        transcript = await store.load_transcript(session_id=new_id)
        assert [message.content for message in transcript if message.role != "system"] == [
            "Child task", "Child result",
        ]

    asyncio.run(run())


def test_restored_child_comes_from_the_store(tmp_path: Path) -> None:
    async def run() -> None:
        registry = GatedChildRegistry()
        agent = gated_agent(tmp_path, registry)
        child_id = await spawn_child(agent, registry)
        await _finish(agent, registry, child_id)
        restored = gated_agent(tmp_path, GatedChildRegistry(), session_id=agent.session_id)
        assert restored.harness.child_tasks == {}
        thread = await restored.child_thread(child_id)
        assert (thread.status, thread.can_reply, thread.can_fork) == ("completed", False, True)
        assert thread.session_id == (await agent.child_thread(child_id)).session_id
        with pytest.raises(ChildFinished):
            await restored.message_child(child_id, "Hello")
        new_id, _ = await restored.fork_child(child_id)
        assert new_id != thread.session_id

    asyncio.run(run())


def test_unknown_and_other_sessions_children_are_rejected(tmp_path: Path) -> None:
    async def run() -> None:
        registry = GatedChildRegistry()
        agent = gated_agent(tmp_path, registry)
        child_id = await spawn_child(agent, registry)
        for call in (agent.child_thread("nope"), agent.message_child("nope", "hi"), agent.fork_child("nope")):
            with pytest.raises(UnknownChild):
                await call
        parent_session = agent.session_id
        agent.bind_session("another-session")
        assert await agent.child_threads() == []
        with pytest.raises(UnknownChild):
            await agent.message_child(child_id, "hi")
        agent.bind_session(parent_session)
        await _finish(agent, registry, child_id)

    asyncio.run(run())


def test_running_bash_job_is_not_a_child_thread(tmp_path: Path) -> None:
    from core_harness.addons.subagent.background import ChildTask

    async def run() -> None:
        agent = gated_agent(tmp_path, GatedChildRegistry())
        job = asyncio.create_task(asyncio.sleep(10))
        agent.harness.child_tasks["job"] = ChildTask("job", agent.session_id, agent.session_id, "bash:sleep",
                                                     status="background", task=job)
        assert await agent.child_threads() == []
        for call in (agent.child_thread("job"), agent.message_child("job", "hi"), agent.fork_child("job")):
            with pytest.raises(UnknownChild):
                await call
        job.cancel()

    asyncio.run(run())


def test_finished_live_child_without_a_saved_turn_cannot_fork(tmp_path: Path) -> None:
    """can_fork has one source for live and stored children: the store's fork checkpoints."""
    from core_harness.addons.persistence import NullPersistence

    from coding_agent import CodingAgent
    from coding_agent.config import CodingAgentConfig, LearningConfig

    async def run() -> None:
        registry = GatedChildRegistry()
        agent = CodingAgent(registry=registry, model_id="fake:test", workspace=tmp_path,
                            persistence=NullPersistence(),
                            config=CodingAgentConfig(learning=LearningConfig(enabled=False)))
        child_id = await spawn_child(agent, registry)
        await _finish(agent, registry, child_id)
        thread = await agent.child_thread(child_id)
        assert (thread.status, thread.can_reply, thread.can_fork) == ("completed", False, False)

    asyncio.run(run())
