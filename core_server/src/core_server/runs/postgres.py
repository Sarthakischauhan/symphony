"""Durable runs in PostgreSQL, for workers on several hosts. Needs the ``postgres`` extra."""

from __future__ import annotations

import asyncio
import random
from typing import Any, Awaitable, Callable, List, Optional, TypeVar

from psycopg import AsyncConnection, IsolationLevel, errors, sql
from psycopg_pool import AsyncConnectionPool

from core_server.runs.storage import DocumentKind, RunTransaction, StoredRun, StoredWait

T = TypeVar("T")
SCHEMA_VERSION = 1
MAX_CONFLICTS = 100
_CONFLICTS = (errors.SerializationFailure, errors.DeadlockDetected, errors.UniqueViolation)
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS storage_version (version integer NOT NULL)",
    "CREATE TABLE IF NOT EXISTS runs (run_id text PRIMARY KEY, session_id text NOT NULL, mid_run boolean NOT NULL, "
    "due_at double precision, created_at double precision NOT NULL, finished_at double precision, record text NOT NULL)",
    "CREATE INDEX IF NOT EXISTS runs_due ON runs (due_at, created_at)",
    "CREATE INDEX IF NOT EXISTS runs_session ON runs (session_id) WHERE mid_run",
    "CREATE INDEX IF NOT EXISTS runs_finished ON runs (finished_at)",
    "CREATE TABLE IF NOT EXISTS events (run_id text NOT NULL REFERENCES runs ON DELETE CASCADE, "
    "ordinal integer NOT NULL, event text NOT NULL, PRIMARY KEY (run_id, ordinal))",
    "CREATE TABLE IF NOT EXISTS waits (token text PRIMARY KEY, run_id text NOT NULL REFERENCES runs ON DELETE CASCADE, "
    "created_at double precision NOT NULL, record text NOT NULL)",
    "CREATE INDEX IF NOT EXISTS waits_run ON waits (run_id, created_at)",
    "CREATE TABLE IF NOT EXISTS documents (kind text NOT NULL, key text NOT NULL, value text NOT NULL, "
    "PRIMARY KEY (kind, key))",
    "CREATE TABLE IF NOT EXISTS session_locks (session_id text PRIMARY KEY, locks bigint NOT NULL)",
)


class PostgresRunStorage:
    """Keeps its tables in their own ``schema``, created on first use."""

    def __init__(self, url: str, *, schema: str = "symphony", max_connections: int = 10) -> None:
        self.schema = schema
        self._pool = AsyncConnectionPool(url, min_size=1, max_size=max_connections, open=False,
                                         configure=self._configure, check=AsyncConnectionPool.check_connection)
        self._opening = asyncio.Lock()
        self._ready = False

    async def transaction(self, work: Callable[[RunTransaction], Awaitable[T]]) -> T:
        if not self._ready:
            await self._open()
        for conflicts in range(MAX_CONFLICTS):
            try:
                async with self._pool.connection() as db:
                    return await work(_PostgresTransaction(db))
            except _CONFLICTS:
                if conflicts == MAX_CONFLICTS - 1:
                    raise
            await asyncio.sleep(random.uniform(0, min(0.1, 0.002 * 2 ** min(conflicts, 10))))
        raise AssertionError("unreachable")

    async def close(self) -> None:
        await self._pool.close()

    async def _configure(self, db: AsyncConnection[Any]) -> None:
        await db.set_autocommit(True)
        await db.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema)))
        await db.set_autocommit(False)
        await db.set_isolation_level(IsolationLevel.REPEATABLE_READ)

    async def _open(self) -> None:
        async with self._opening:
            if self._ready:
                return
            await self._pool.open(wait=True)
            async with self._pool.connection() as db:
                await db.set_isolation_level(IsolationLevel.READ_COMMITTED)
                await db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"symphony-runs:{self.schema}",))
                await db.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema)))
                for statement in _SCHEMA:
                    await db.execute(statement)
                row = await (await db.execute("SELECT version FROM storage_version")).fetchone()
                if row is None:
                    await db.execute("INSERT INTO storage_version VALUES (%s)", (SCHEMA_VERSION,))
                elif row[0] != SCHEMA_VERSION:
                    raise ValueError(f"schema {self.schema} has run storage version {row[0]}; "
                                     f"this release reads version {SCHEMA_VERSION}")
                await db.commit()
                await db.set_isolation_level(IsolationLevel.REPEATABLE_READ)
            self._ready = True


class _PostgresTransaction:
    def __init__(self, db: AsyncConnection[Any]) -> None:
        self.db = db

    async def get_run(self, run_id: str) -> Optional[StoredRun]:
        return await self._run("SELECT record FROM runs WHERE run_id = %s", run_id)

    async def put_run(self, run: StoredRun) -> None:
        await self.db.execute(
            "INSERT INTO runs (run_id, session_id, mid_run, due_at, created_at, finished_at, record) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (run_id) DO UPDATE SET mid_run = excluded.mid_run, "
            "due_at = excluded.due_at, finished_at = excluded.finished_at, record = excluded.record",
            (run.run_id, run.session_id, run.mid_run, run.due_at, run.created_at, run.finished_at,
             run.model_dump_json()))

    async def due_run(self, now: float) -> Optional[StoredRun]:
        return await self._run(
            "SELECT record FROM runs AS r WHERE due_at <= %s AND NOT EXISTS (SELECT 1 FROM runs AS o "
            "WHERE o.session_id = r.session_id AND o.mid_run AND o.run_id <> r.run_id) "
            "ORDER BY due_at, created_at LIMIT 1", now)

    async def count_unfinished(self) -> int:
        return (await self._rows("SELECT count(*) FROM runs WHERE finished_at IS NULL"))[0][0]

    async def lock_session(self, session_id: str) -> None:
        await self.db.execute("INSERT INTO session_locks VALUES (%s, 1) ON CONFLICT (session_id) "
                              "DO UPDATE SET locks = session_locks.locks + 1", (session_id,))

    async def delete_finished(self, before: float) -> int:
        await self.db.execute("DELETE FROM documents WHERE kind = 'request' AND key IN "
                              "(SELECT run_id FROM runs WHERE finished_at < %s)", (before,))
        return (await self.db.execute("DELETE FROM runs WHERE finished_at < %s", (before,))).rowcount

    async def add_event(self, run_id: str, ordinal: int, event: str) -> None:
        await self.db.execute("INSERT INTO events (run_id, ordinal, event) VALUES (%s, %s, %s)",
                              (run_id, ordinal, event))

    async def events(self, run_id: str, after: int) -> List[tuple[int, str]]:
        return await self._rows("SELECT ordinal, event FROM events WHERE run_id = %s AND ordinal > %s "
                                "ORDER BY ordinal", run_id, after)

    async def get_wait(self, token: str) -> Optional[StoredWait]:
        rows = await self._rows("SELECT record FROM waits WHERE token = %s", token)
        return StoredWait.model_validate_json(rows[0][0]) if rows else None

    async def put_wait(self, wait: StoredWait) -> None:
        await self.db.execute("INSERT INTO waits (token, run_id, created_at, record) VALUES (%s, %s, %s, %s) "
                              "ON CONFLICT (token) DO UPDATE SET record = excluded.record",
                              (wait.token, wait.run_id, wait.created_at, wait.model_dump_json()))

    async def waits(self, run_id: str) -> List[StoredWait]:
        rows = await self._rows("SELECT record FROM waits WHERE run_id = %s ORDER BY created_at, token", run_id)
        return [StoredWait.model_validate_json(row[0]) for row in rows]

    async def get_document(self, kind: DocumentKind, key: str) -> Optional[str]:
        rows = await self._rows("SELECT value FROM documents WHERE kind = %s AND key = %s", kind, key)
        return rows[0][0] if rows else None

    async def save_document(self, kind: DocumentKind, key: str, value: str) -> None:
        await self.db.execute("INSERT INTO documents (kind, key, value) VALUES (%s, %s, %s) "
                              "ON CONFLICT (kind, key) DO UPDATE SET value = excluded.value", (kind, key, value))

    async def _rows(self, query: str, *parameters: Any) -> List[Any]:
        return await (await self.db.execute(query, parameters)).fetchall()

    async def _run(self, query: str, *parameters: Any) -> Optional[StoredRun]:
        rows = await self._rows(query, *parameters)
        return StoredRun.model_validate_json(rows[0][0]) if rows else None
