"""Background bash: job registry, output/stop actions, and the harness completion wake."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from coding_agent.config.config import BashConfig, CodingAgentConfig, LearningConfig, ToolsConfig
from coding_agent.storage.inbox import SqliteInboxStore, inbox_path
from coding_agent.tools.bash import BashTool
from coding_agent.tools.support.bash_jobs import BashJobs
from core_ai.content import text_from_content
from scripted_registry import ScriptedRegistry

from coding_agent import CodingAgent
from core_harness import CoreHarness, EventSink, HarnessConfig, InboxAddon, MemoryInboxStore, parse_envelope


def _fake_harness() -> CoreHarness:
    return CoreHarness(registry=None, model_id="fake:model", system_prompt="", config=HarnessConfig(),
                       session_id="s1", agent_id="parent")


async def _reports(harness: CoreHarness) -> list:
    return await harness.inbox.store.items("s1")


def _bodies(messages: list) -> list[str]:
    texts = [text_from_content(m.content) for m in messages if m.role == "user"]
    return [parsed[1] for text in texts if (parsed := parse_envelope(text)) is not None]


@pytest.mark.slow
def test_background_job_outlives_foreground_cap_and_wakes_the_loop_once(tmp_path: Path) -> None:
    command = "sleep 2; echo job-finished"
    registry = ScriptedRegistry({"build it": [[("bash", {"command": command, "background": True})]]})
    sink = EventSink()
    config = CodingAgentConfig(
        learning=LearningConfig(enabled=False),
        tools=ToolsConfig(bash=BashConfig(default_timeout_seconds=1, max_timeout_seconds=1)),
        unattended=True,
    )
    agent = CodingAgent(
        registry=registry,
        model_id="fake:test-model",
        workspace=tmp_path,  # type: ignore[arg-type]
        sink=sink,
        config=config,
    )
    async def run() -> None:
        started = time.monotonic()
        result = await agent.run("build it")
        assert time.monotonic() - started < 2
        assert result.output_text == "all done"
        (job,) = agent.harness.child_tasks.values()
        assert not job.task.done()
        await job.task
        await agent.run("follow up")

    asyncio.run(run())

    types = [event.event_type for event in sink.events]
    assert "waiting_for_children" not in types
    bash_calls = [
        e for e in sink.events if e.event_type == "tool_execution_started" and e.payload["tool_name"] == "bash"
    ]
    assert len(bash_calls) == 1
    assert len(registry.calls) == 3
    wakes = [body for body in _bodies(registry.calls[2]) if body.startswith("Background job")]
    assert len(wakes) == 1
    assert "exit=0" in wakes[0] and "job-finished" in wakes[0] and "Full log:" in wakes[0]
    assert not _bodies(registry.calls[1])


def test_output_and_stop_actions(tmp_path: Path) -> None:
    jobs = BashJobs(tmp_path / "jobs", max_seconds=60)
    harness = _fake_harness()
    jobs.bind(harness)
    tool = BashTool(tmp_path, jobs=jobs)

    async def _run() -> None:
        started = await tool.execute(sink=None, args={"command": "echo hello-job; sleep 30", "background": True})
        assert "servers" not in tool.parameters["properties"]["background"]["description"]
        job_id = started.split()[3]
        assert (tmp_path / "jobs" / f"{job_id}.log").as_posix() in started
        await asyncio.sleep(0.3)
        output = await tool.execute(sink=None, args={"action": "output", "job_id": job_id})
        assert output.startswith(f"job {job_id} running") and "hello-job" in output
        assert list(jobs.running()) == [job_id] and jobs.running()[job_id] > 1
        stopped = await tool.execute(sink=None, args={"action": "stop", "job_id": job_id})
        assert stopped == f"stopped background job {job_id}"
        await harness.child_tasks[job_id].task
        assert jobs.running() == {}
        (report,) = await _reports(harness)
        assert report.text.startswith(f"Background job {job_id} stopped after ")
        assert report.payload["status"] == "stopped" and report.wake is False
        missing = await tool.execute(sink=None, args={"action": "output", "job_id": "nope"})
        assert missing.startswith("error: unknown background job")
        assert (await tool.execute(sink=None, args={"action": "stop"})).startswith("error: job_id is required")

    asyncio.run(_run())


def test_cancelling_the_watcher_kills_the_process_group(tmp_path: Path) -> None:
    jobs = BashJobs(tmp_path / "jobs", max_seconds=60)
    harness = _fake_harness()
    jobs.bind(harness)

    async def _run() -> None:
        await jobs.start("sleep 30", tmp_path)
        (record,) = harness.child_tasks.values()
        assert record.status == "background"
        record.task.cancel()
        await asyncio.gather(record.task, return_exceptions=True)
        assert jobs.running() == {}
        assert record.status == "cancelled"
        (report,) = await _reports(harness)
        assert report.payload["status"] == "cancelled" and report.wake is False

    asyncio.run(_run())


@pytest.mark.slow
def test_background_timeout_uses_max_background_seconds(tmp_path: Path) -> None:
    jobs = BashJobs(tmp_path / "jobs", max_seconds=1)
    harness = _fake_harness()
    jobs.bind(harness)

    async def _run() -> None:
        await jobs.start("echo before; sleep 30", tmp_path)
        (record,) = harness.child_tasks.values()
        await record.task
        (report,) = await _reports(harness)
        assert "timed out (max_background_seconds=1)" in report.text and "before" in report.text
        assert report.payload["status"] == "timeout"

    asyncio.run(_run())


def test_on_close_wake_marks_the_completion_as_waking(tmp_path: Path) -> None:
    jobs = BashJobs(tmp_path / "jobs", max_seconds=60)
    harness = _fake_harness()
    jobs.bind(harness)
    tool = BashTool(tmp_path, jobs=jobs)

    async def _run() -> None:
        started = await tool.execute(
            sink=None, args={"command": "echo done; exit 3", "background": True, "on_close": "wake"}
        )
        assert "continues automatically" in started
        job_id = started.split()[3]
        await harness.child_tasks[job_id].task
        (report,) = await _reports(harness)
        assert report.wake is True and report.kind == "job" and report.source_id == job_id
        assert report.key == f"job:{job_id}:closed"
        assert report.payload["status"] == "exit" and report.payload["exit_code"] == 3
        assert report.text.startswith(f"Background job {job_id} exit=3 after ") and "done" in report.text
        assert await harness.inbox.waiting() == [report.id]

    asyncio.run(_run())


def test_stopping_a_waking_job_does_not_wake(tmp_path: Path) -> None:
    jobs = BashJobs(tmp_path / "jobs", max_seconds=60)
    harness = _fake_harness()
    jobs.bind(harness)

    async def _run() -> None:
        started = await jobs.start("sleep 30", tmp_path, on_close="wake")
        job_id = started.split()[3]
        await jobs.stop(job_id)
        await harness.child_tasks[job_id].task
        (report,) = await _reports(harness)
        assert report.wake is False and report.payload["status"] == "stopped"

    asyncio.run(_run())


def test_unknown_close_policy_is_rejected(tmp_path: Path) -> None:
    jobs = BashJobs(tmp_path / "jobs", max_seconds=60)
    jobs.bind(_fake_harness())
    assert asyncio.run(jobs.start("true", tmp_path, on_close="callback")).startswith("error: on_close")


def test_background_without_registry_is_an_error(tmp_path: Path) -> None:
    tool = BashTool(tmp_path)
    result = asyncio.run(tool.execute(sink=None, args={"command": "echo hi", "background": True}))
    assert result.startswith("error: background jobs are not available")


class _SlowInboxStore(MemoryInboxStore):
    def __init__(self, delay: float = 0.05) -> None:
        super().__init__()
        self.delay = delay
        self.put_started = asyncio.Event()

    async def put(self, item):
        self.put_started.set()
        await asyncio.sleep(self.delay)
        return await super().put(item)


def test_aclose_cancels_and_settles_watchers_before_returning(tmp_path: Path) -> None:
    store = _SlowInboxStore(delay=0.05)
    harness = CoreHarness(
        registry=None,
        model_id="fake:model",
        system_prompt="",
        config=HarnessConfig(),
        session_id="s1",
        agent_id="parent",
        addons=[InboxAddon(store)],
    )
    jobs = BashJobs(tmp_path / "jobs", max_seconds=60)
    jobs.bind(harness)

    async def _run() -> None:
        started = await jobs.start("sleep 30", tmp_path, on_close="wake")
        job_id = started.split()[3]
        record = harness.child_tasks[job_id]
        await jobs.aclose()
        assert record.task.done()
        assert record.status == "cancelled"
        assert jobs.running() == {}
        (report,) = await store.items("s1")
        assert report.key == f"job:{job_id}:closed"
        assert report.payload["status"] == "cancelled"
        assert report.wake is False

    asyncio.run(_run())


def test_aclose_preserves_report_for_job_finishing_during_shutdown(tmp_path: Path) -> None:
    store = _SlowInboxStore(delay=0.08)
    harness = CoreHarness(
        registry=None,
        model_id="fake:model",
        system_prompt="",
        config=HarnessConfig(),
        session_id="s1",
        agent_id="parent",
        addons=[InboxAddon(store)],
    )
    jobs = BashJobs(tmp_path / "jobs", max_seconds=60)
    jobs.bind(harness)

    async def _run() -> None:
        started = await jobs.start("echo finished-in-time", tmp_path, on_close="wake")
        job_id = started.split()[3]
        record = harness.child_tasks[job_id]
        await asyncio.wait_for(store.put_started.wait(), timeout=5.0)
        await jobs.aclose()
        assert record.task.done()
        (report,) = await store.items("s1")
        assert report.key == f"job:{job_id}:closed"
        assert report.payload["status"] == "exit"
        assert report.payload["exit_code"] == 0
        assert report.wake is True
        assert "finished-in-time" in report.text

    asyncio.run(_run())


def test_agent_shutdown_settles_background_jobs_before_closing_harness_and_inbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    config = CodingAgentConfig(learning=LearningConfig(enabled=False), unattended=True)
    agent = CodingAgent(
        registry=None,
        model_id="fake:test-model",
        workspace=tmp_path,
        config=config,
    )
    order: list[str] = []
    orig_jobs_aclose = agent.bash_jobs.aclose
    orig_harness_aclose = agent.harness.aclose
    orig_inbox_close = agent.harness.inbox.close

    async def _jobs_aclose() -> None:
        order.append("bash_jobs.aclose")
        await orig_jobs_aclose()

    async def _harness_aclose() -> None:
        order.append("harness.aclose")
        await orig_harness_aclose()

    async def _inbox_close() -> None:
        order.append("inbox.close")
        await orig_inbox_close()

    monkeypatch.setattr(agent.bash_jobs, "aclose", _jobs_aclose)
    monkeypatch.setattr(agent.harness, "aclose", _harness_aclose)
    monkeypatch.setattr(agent.harness.inbox, "close", _inbox_close)

    async def _run() -> str:
        started = await agent.bash_jobs.start("sleep 30", tmp_path, on_close="wake")
        job_id = started.split()[3]
        record = agent.harness.child_tasks[job_id]
        await agent.shutdown()
        assert record.task.done()
        assert agent.bash_jobs.running() == {}
        return job_id

    job_id = asyncio.run(_run())
    assert order == ["bash_jobs.aclose", "harness.aclose", "inbox.close"]

    reopened = SqliteInboxStore(inbox_path())
    try:
        items = asyncio.run(reopened.items(agent.session_id))
    finally:
        reopened.close()
    assert len(items) == 1
    assert items[0].key == f"job:{job_id}:closed"
    assert items[0].payload["status"] == "cancelled"
    assert items[0].wake is False
