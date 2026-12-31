"""PostgreSQL only. The shared contract runs with ``SYMPHONY_RUN_STORAGE=run_storages:postgres``."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from core_server.cli import _storage
from core_server.runs.postgres import PostgresRunStorage
from core_server.runs.store import RunStore
from run_storages import postgres

from core_server import RunContext, RunRequest, RunSubmission, SQLiteRunStorage

needs_postgres = pytest.mark.skipif("SYMPHONY_TEST_POSTGRES" not in os.environ, reason="no test database")


@needs_postgres
def test_workers_that_start_together_create_one_schema_and_share_the_runs(tmp_path: Path) -> None:
    async def scenario() -> None:
        stores = [RunStore(postgres(tmp_path)) for _ in range(5)]
        await asyncio.gather(*(store.insert(f"r{n}", RunSubmission(RunContext(f"s{n}"), RunRequest(message="go")))
                               for n, store in enumerate(stores)))
        claims = await asyncio.gather(*(store.claim(f"w{n}") for n, store in enumerate(stores)))
        assert {claim.run.run_id for claim in claims if claim} == {f"r{n}" for n in range(5)}
        for store in stores:
            await store.close()

    asyncio.run(scenario())


@needs_postgres
def test_a_schema_from_a_newer_release_is_refused(tmp_path: Path) -> None:
    async def scenario() -> None:
        first = postgres(tmp_path)
        await RunStore(first).prune(0)
        await first.transaction(lambda tx: tx.db.execute("UPDATE storage_version SET version = 99"))  # type: ignore
        await first.close()
        second = postgres(tmp_path)
        with pytest.raises(ValueError, match="version 99"):
            await RunStore(second).prune(0)
        await second.close()

    asyncio.run(scenario())


def test_the_command_line_picks_the_database(tmp_path: Path) -> None:
    async def scenario() -> None:
        assert isinstance(_storage(str(tmp_path / "runs.db")), SQLiteRunStorage)
        assert isinstance(_storage("postgresql://db.example/runs"), PostgresRunStorage)

    asyncio.run(scenario())
