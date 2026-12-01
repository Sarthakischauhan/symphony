"""Finished-run retention and session-lock release in RunManager."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from core_harness.models import ControlPlaneEvent
from fastapi.testclient import TestClient

from core_server import RunContext, RunManager, ServerConfig, create_app
from core_server.runs import RunNotFoundError, RunRecord
from test_server import FakeRegistry


def test_run_manager_forgets_the_oldest_finished_runs_past_its_bound() -> None:
    async def scenario() -> None:
        manager = RunManager(max_finished_runs=2)

        async def execute(_: str, __: Any) -> None:
            return None

        records = []
        for index in range(3):
            record = await manager.start(RunContext(session_id=f"s{index}"), execute)
            assert record.task is not None
            await record.task
            records.append(record)
        with pytest.raises(RunNotFoundError):
            await manager.get(records[0].run_id)
        for record in records[1:]:
            assert (await manager.get(record.run_id)).status == "completed"
        assert manager._session_locks == {}

    asyncio.run(scenario())


def test_run_manager_keeps_a_session_lock_while_a_run_still_waits_on_it() -> None:
    async def scenario() -> None:
        manager = RunManager()
        release = asyncio.Event()

        async def execute(_: str, __: Any) -> None:
            await release.wait()

        context = RunContext(session_id="shared")
        first = await manager.start(context, execute)
        second = await manager.start(context, execute)
        await asyncio.sleep(0)
        assert first.task is not None and second.task is not None
        await manager.cancel(first.run_id)
        assert first.status == "cancelled"
        assert "shared" in manager._session_locks
        release.set()
        await second.task
        assert second.status == "completed"
        assert manager._session_locks == {}

    asyncio.run(scenario())


def test_run_manager_rejects_a_non_positive_finished_run_bound() -> None:
    with pytest.raises(ValueError, match="max_finished_runs"):
        RunManager(max_finished_runs=0)


def test_evicted_runs_are_not_found_over_http() -> None:
    config = ServerConfig(registry=FakeRegistry(), model_id="openai:test")
    app = create_app(config, run_manager=RunManager(max_finished_runs=1))
    with TestClient(app) as client:
        first, _ = run_and_read_with(client, {"message": "one"})
        second, _ = run_and_read_with(client, {"message": "two"})
        assert client.get(f"/runs/{first['run_id']}").status_code == 404
        assert client.get(f"/runs/{second['run_id']}").json()["status"] == "completed"


def run_and_read_with(client: TestClient, payload: dict[str, Any]) -> tuple[dict[str, Any], str]:
    accepted = client.post("/runs", json=payload)
    assert accepted.status_code == 202
    run = accepted.json()
    with client.stream("GET", run["events_url"]) as response:
        return run, response.read().decode()


class AdoptingRunManager(RunManager):
    """Osmo's ``_AdoptingRunManager``: schedules a record it did not create, as ``recover()`` does."""

    async def adopt(self, record: RunRecord, run: Any) -> RunRecord:
        async with self._lock:
            self._runs[record.run_id] = record
            session_lock = self._session_locks.setdefault(record.context.session_id, asyncio.Lock())
            record.task = asyncio.create_task(self._execute(record, session_lock, run))
        return record


async def _never_called(_: str, __: Any) -> None:
    raise AssertionError("a run cancelled before its first step must not execute")


async def _replay(manager: RunManager, run_id: str) -> list[str]:
    async def collect() -> list[str]:
        return [event.event_type async for _, event in manager.events(run_id)]

    return await asyncio.wait_for(collect(), timeout=1)


def test_cancel_before_the_first_step_finishes_the_run_and_frees_its_slot() -> None:
    async def scenario() -> None:
        manager = RunManager(max_outstanding_runs=1)
        record = await manager.start(RunContext(session_id="s"), _never_called)
        await manager.cancel(record.run_id)
        assert record.status == "cancelled"
        assert record.finished_at is not None
        assert manager._session_locks == {}
        assert await _replay(manager, record.run_id) == []
        after = await manager.start(RunContext(session_id="s"), lambda _, __: asyncio.sleep(0))
        assert after.task is not None
        await after.task
        assert after.status == "completed"

    asyncio.run(scenario())


def test_shutdown_right_after_recover_finishes_adopted_runs() -> None:
    async def scenario() -> None:
        manager = AdoptingRunManager()
        resumed = [
            RunRecord(
                run_id=f"run-{index}",
                context=RunContext(session_id=f"session-{index % 2}"),
                events=[ControlPlaneEvent.typed("run_started", {})],
            )
            for index in range(3)
        ]
        for record in resumed:
            await manager.adopt(record, _never_called)
        await manager.shutdown()  # same step as recover(): no task has started
        assert [record.status for record in resumed] == ["cancelled"] * 3
        assert manager._session_locks == {}
        for record in resumed:
            assert await _replay(manager, record.run_id) == ["run_started"]

    asyncio.run(scenario())
