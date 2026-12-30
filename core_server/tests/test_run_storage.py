"""What every run storage adapter must do. See ``run_storages`` to run it against your own."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path
from typing import Awaitable, Callable

import pytest
from core_server.runs.store import LeaseLost, RunStore
from run_storages import MemoryRunStorage, open_storage

from core_harness import ControlPlaneEvent
from core_server import (
    DurableRunBackend,
    RunContext,
    RunExecutor,
    RunRequest,
    RunStorage,
    RunSubmission,
    RunTransaction,
    ServerConfig,
    SQLiteRunStorage,
    StoredRun,
    StoredWait,
)

DONE = ControlPlaneEvent.typed("run_completed", {})
Check = Callable[[RunStorage], Awaitable[None]]


@pytest.fixture(params=["configured", "memory"])
def check(request: pytest.FixtureRequest, tmp_path: Path) -> Callable[[Check], None]:
    def run(scenario: Check) -> None:
        async def main() -> None:
            storage = MemoryRunStorage() if request.param == "memory" else open_storage(tmp_path / "runs.db")
            try:
                await scenario(storage)
            finally:
                await storage.close()

        asyncio.run(main())

    return run


def submission(session: str = "s") -> RunSubmission:
    return RunSubmission(RunContext(session, metadata={"team": "a"}), RunRequest(message="go"))


def test_records_come_back_as_they_were_saved(check: Callable[[Check], None]) -> None:
    async def scenario(storage: RunStorage) -> None:
        run = StoredRun(run_id="r", session_id="s", metadata={"a": [1, None]}, due_at=5.5, created_at=1.25)
        waits = [StoredWait(token=name, run_id="r", name=name, kind="signal", created_at=at)
                 for name, at in (("late", 2.0), ("early", 1.0))]

        async def write(tx: RunTransaction) -> None:
            await tx.put_run(run)
            for wait in reversed(waits):
                await tx.put_wait(wait)
            for ordinal in (1, 2, 3):
                await tx.add_event("r", ordinal, f'{{"n": {ordinal}, "text": "é😀"}}')
            await tx.save_document("conversation", "s", "old")
            await tx.save_document("conversation", "s", "new")

        async def read(tx: RunTransaction) -> None:
            assert await tx.get_run("r") == run and await tx.get_run("x") is None
            assert [wait.name for wait in await tx.waits("r")] == ["early", "late"]
            assert await tx.get_wait("late") == waits[0] and await tx.get_wait("x") is None
            assert [tuple(row) for row in await tx.events("r", 1)] == [
                (2, '{"n": 2, "text": "é😀"}'), (3, '{"n": 3, "text": "é😀"}')]
            assert await tx.get_document("conversation", "s") == "new"
            assert await tx.get_document("checkpoint", "s") is None

        await storage.transaction(write)
        await storage.transaction(read)

    check(scenario)


def test_a_failed_transaction_leaves_nothing_behind(check: Callable[[Check], None]) -> None:
    async def scenario(storage: RunStorage) -> None:
        async def write(tx: RunTransaction) -> None:
            await tx.put_run(StoredRun(run_id="r", session_id="s", created_at=1))
            await tx.save_document("request", "r", "{}")
            raise KeyError("stop")

        with pytest.raises(KeyError):
            await storage.transaction(write)
        assert await storage.transaction(lambda tx: tx.get_run("r")) is None
        assert await storage.transaction(lambda tx: tx.get_document("request", "r")) is None

    check(scenario)


def test_the_earliest_due_run_is_found_and_a_busy_session_is_skipped(check: Callable[[Check], None]) -> None:
    async def scenario(storage: RunStorage) -> None:
        async def write(tx: RunTransaction) -> None:
            for name, session, due, mid in (("busy", "a", 90, True), ("blocked", "a", 1, False), ("second", "b", 3, False),
                                            ("first", "c", 2, False), ("never", "d", None, False)):
                await tx.put_run(StoredRun(run_id=name, session_id=session, due_at=due, mid_run=mid, created_at=1))

        await storage.transaction(write)

        async def due(now: float) -> str | None:
            run = await storage.transaction(lambda tx: tx.due_run(now))
            return None if run is None else run.run_id

        assert [await due(1.5), await due(3)] == [None, "first"]
        assert await storage.transaction(lambda tx: tx.count_unfinished()) == 5

    check(scenario)


def test_a_stale_worker_cannot_write(check: Callable[[Check], None]) -> None:
    async def scenario(storage: RunStorage) -> None:
        store = RunStore(storage, lease_seconds=0.2)
        await store.insert("r", submission())
        old = await store.claim("a")
        assert old is not None and await store.claim("b") is None
        await asyncio.sleep(0.25)
        new = await store.claim("b")
        assert new is not None and (new.run.reason, new.run.attempts) == ("restart", 1)
        for write in (store.renew(old), store.append_event(old, DONE), store.finish(old, "completed", DONE),
                      store.release(old)):
            with pytest.raises(LeaseLost):
                await write
        assert await store.finish(new, "completed", DONE) == "completed"

    check(scenario)


def test_concurrent_workers_never_share_a_run_or_a_session(check: Callable[[Check], None]) -> None:
    async def scenario(storage: RunStorage) -> None:
        store = RunStore(storage)
        for index in range(12):
            await store.insert(f"r{index}", submission(f"s{index % 4}"))
        claims = [claim for claim in await asyncio.gather(*(store.claim(f"w{n}") for n in range(12))) if claim]
        assert len(claims) == 4
        assert len({claim.run.session_id for claim in claims}) == 4

    check(scenario)


def test_a_signal_sent_many_times_at_once_is_accepted_once(check: Callable[[Check], None]) -> None:
    async def scenario(storage: RunStorage) -> None:
        store = RunStore(storage)
        await store.insert("r", submission())
        claim = await store.claim("w")
        assert claim is not None
        wait = await store.open_wait(claim, "review", "signal", None)
        assert await store.open_wait(claim, "review", "signal", None) == wait
        answers = await asyncio.gather(*(store.signal(wait.token, f"{n}") for n in range(8)),
                                       store.finish(claim, "completed", DONE))
        assert answers.count(True) == 1
        again = await store.claim("w")
        assert again is not None and str(again.run.input).count("[signal received: review]") == 1
        assert await store.claim("w") is None

    check(scenario)


def test_parallel_events_keep_one_order(check: Callable[[Check], None]) -> None:
    async def scenario(storage: RunStorage) -> None:
        store = RunStore(storage)
        await store.insert("r", submission())
        claim = await store.claim("w")
        assert claim is not None
        await asyncio.gather(*(store.append_event(claim, ControlPlaneEvent.typed("e", {"n": n})) for n in range(20)))
        finished, events = await store.events("r", 0)
        assert not finished and [ordinal for ordinal, _ in events] == list(range(1, 21))
        assert {event.payload["n"] for _, event in events} == set(range(20))

    check(scenario)


def test_prune_removes_old_finished_runs_only(check: Callable[[Check], None]) -> None:
    async def scenario(storage: RunStorage) -> None:
        store = RunStore(storage)
        for name in ("old", "open"):
            await store.insert(name, submission(name))
        await store.cancel("old")
        assert await store.prune(time.time() + 1) == 1
        assert (await store.get("open")).status == "queued"
        with pytest.raises(KeyError):
            await store.get("old")
        assert await storage.transaction(lambda tx: tx.get_document("request", "old")) is None
        assert await storage.transaction(lambda tx: tx.events("old", 0)) == []

    check(scenario)


def test_the_backend_runs_on_any_adapter() -> None:
    from test_durable_runs import Registry, text, until

    async def scenario() -> None:
        async def reply(messages: object, count: int) -> list:
            return text("done")

        config = ServerConfig(registry=Registry(reply), model_id="fake:m")  # type: ignore[arg-type]
        server = DurableRunBackend(RunExecutor(config), MemoryRunStorage(), poll_seconds=0.02)
        run = await server.submit(submission())
        assert (await until(server, run.run_id, "completed", "failed")).status == "completed"
        await server.shutdown()

    asyncio.run(scenario())


def test_sqlite_refuses_a_file_from_a_newer_release_and_keeps_it_private(tmp_path: Path) -> None:
    path = tmp_path / "runs.db"
    SQLiteRunStorage(path)
    assert path.stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 99")
    with pytest.raises(ValueError, match="version 99"):
        SQLiteRunStorage(path)
