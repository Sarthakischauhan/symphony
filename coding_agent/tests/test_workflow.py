from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from coding_agent.config.config import CodingAgentConfig, LearningConfig
from scripted_registry import ScriptedRegistry

from coding_agent import CodingAgent, StepInterrupted, Workflow, WorkflowPaused


def agent(root, session="issue-18"):
    return CodingAgent(
        workspace=root,
        session_id=session,
        model_id="fake:test-model",
        registry=ScriptedRegistry({}),
        config=CodingAgentConfig(learning=LearningConfig(enabled=False)),
    )


def test_resume_prompt_and_gate(tmp_path):
    async def run():
        first = agent(tmp_path)
        try:
            with pytest.raises(WorkflowPaused, match="review"), Workflow(first) as flow:
                assert await flow.prompt("plan", "Plan a fix") == "all done"
                flow.wait("review")
            assert len(first.registry.calls) == 1
        finally:
            await first.shutdown()

        second = agent(tmp_path)
        try:
            with Workflow(second) as flow:
                assert await flow.prompt("plan", "Plan a fix") == "all done"
                assert flow.wait("review", "approved") == "approved"
                await flow.prompt("implement", "Implement the plan")
            assert len(second.registry.calls) == 1
            assert [m.content for m in second.registry.calls[0] if m.role == "user"] == [
                "Plan a fix",
                "Implement the plan",
            ]
            with Workflow(second) as flow:
                await flow.prompt("plan", "Plan a fix")
                assert flow.wait("review") == "approved"
                await flow.prompt("implement", "Implement the plan")
            assert len(second.registry.calls) == 1
        finally:
            await second.shutdown()

    asyncio.run(run())


def test_replay_guards(tmp_path):
    async def run():
        a = agent(tmp_path)
        other = agent(tmp_path / "other")
        try:
            with Workflow(a) as flow:
                with pytest.raises(RuntimeError, match="owned"), Workflow(a):
                    pytest.fail("claimed twice")
                with pytest.raises(RuntimeError, match="sequentially"):
                    await asyncio.create_task(flow.prompt("bad", "parallel"))
                await flow.prompt("plan", "Plan")
                with pytest.raises(ValueError, match="Duplicate"):
                    await flow.prompt("plan", "Again")
            with pytest.raises(ValueError, match="different workspace"), Workflow(other):
                pytest.fail("workspace mismatch")
            with pytest.raises(ValueError, match="changed"), Workflow(a) as flow:
                await flow.prompt("plan", "Changed")
            with pytest.raises(ValueError, match="changed"), Workflow(a) as flow:
                flow.wait("different")
        finally:
            await a.shutdown()
            await other.shutdown()

    asyncio.run(run())


def test_process_death_does_not_repeat_side_effects(tmp_path):
    script = """
import asyncio, os, sys
from pathlib import Path
from test_workflow import agent, Workflow
async def run():
    async def record(value):
        with (root / "effects").open("a") as file:
            file.write(value)
        if value == "B":
            os._exit(42)
        return {"recorded": value}
    root = Path(sys.argv[1])
    with Workflow(agent(root)) as flow:
        await flow.step("first", record, "A")
        await flow.step("second", record, "B")
asyncio.run(run())
"""
    tests = str(Path(__file__).parent)
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        timeout=30,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([tests, *sys.path])},
    )
    assert result.returncode == 42

    async def run():
        async def record(value):
            return {"retried": value}

        a = agent(tmp_path)
        try:
            with pytest.raises(StepInterrupted, match="second"), Workflow(a) as flow:
                assert await flow.step("first", record, "A") == {"recorded": "A"}
                await flow.step("second", record, "B")
            with Workflow(a, retry="second") as flow:
                await flow.step("first", record, "A")
                assert await flow.step("second", record, "B") == {"retried": "B"}
            assert (tmp_path / "effects").read_text() == "AB"
        finally:
            await a.shutdown()

    asyncio.run(run())


def test_cancellation_releases_session_and_requires_explicit_retry(tmp_path):
    async def run():
        a = agent(tmp_path)
        started = asyncio.Event()

        async def work():
            started.set()
            await asyncio.Event().wait()

        async def launch():
            with Workflow(a) as flow:
                await flow.step("publish", work)

        try:
            task = asyncio.create_task(launch())
            await asyncio.wait_for(started.wait(), timeout=3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            with pytest.raises(StepInterrupted), Workflow(a, retry="other") as flow:
                await flow.step("publish", work)
        finally:
            await a.shutdown()

    asyncio.run(run())


def test_step_outputs_are_snapshots(tmp_path):
    async def run():
        a = agent(tmp_path)
        calls = []

        async def collect(key):
            calls.append(key)
            return {"files": [key]}

        try:
            with Workflow(a) as flow:
                value = await flow.step("collect", collect, "a")
                value["files"].append("b")
                flow.wait("review", "ok")
            with Workflow(a) as flow:
                assert await flow.step("collect", collect, "a") == {"files": ["a"]}
            assert calls == ["a"]
            with pytest.raises(ValueError, match="changed"), Workflow(a) as flow:
                await flow.step("collect", collect, "b")
        finally:
            await a.shutdown()

    asyncio.run(run())
