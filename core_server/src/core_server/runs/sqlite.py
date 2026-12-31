from __future__ import annotations

import asyncio
import sqlite3
import threading
from pathlib import Path
from typing import Any, Awaitable, Callable, Generator, List, Optional, TypeVar, cast

from core_server.runs.storage import DocumentKind, RunTransaction, StoredRun, StoredWait

T = TypeVar("T")
SCHEMA_VERSION = 1
_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    mid_run INTEGER NOT NULL,
    due_at REAL,
    created_at REAL NOT NULL,
    finished_at REAL,
    record TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_due ON runs (due_at, created_at);
CREATE INDEX IF NOT EXISTS runs_session ON runs (session_id, mid_run);
CREATE INDEX IF NOT EXISTS runs_finished ON runs (finished_at);
CREATE TABLE IF NOT EXISTS events (
    run_id TEXT NOT NULL REFERENCES runs (run_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    event TEXT NOT NULL,
    PRIMARY KEY (run_id, ordinal)
);
CREATE TABLE IF NOT EXISTS waits (
    token TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs (run_id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    record TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS waits_run ON waits (run_id, created_at);
CREATE TABLE IF NOT EXISTS documents (
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (kind, key)
);
"""


class SQLiteRunStorage:
    """Durable runs in one SQLite file, which several processes on a host can share."""

    def __init__(self, path: str | Path) -> None:
        file = Path(path).expanduser()
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch(mode=0o600)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(file), check_same_thread=False, isolation_level=None, timeout=30.0)
        for pragma in ("journal_mode = WAL", "synchronous = NORMAL", "foreign_keys = ON"):
            self._db.execute(f"PRAGMA {pragma}")
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version not in {0, SCHEMA_VERSION}:
            self._db.close()
            raise ValueError(f"{file} has run storage version {version}; this release reads version {SCHEMA_VERSION}")
        self._db.executescript(_SCHEMA)
        self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    async def transaction(self, work: Callable[[RunTransaction], Awaitable[T]]) -> T:
        return await asyncio.to_thread(self._transact, work)

    async def close(self) -> None:
        with self._lock:
            self._db.close()

    def _transact(self, work: Callable[[RunTransaction], Awaitable[T]]) -> T:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                result = _complete(work(_SQLiteTransaction(self._db)))
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            return result


class _SQLiteTransaction:
    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db

    async def get_run(self, run_id: str) -> Optional[StoredRun]:
        return self._run("SELECT record FROM runs WHERE run_id = ?", run_id)

    async def put_run(self, run: StoredRun) -> None:
        self.db.execute(
            "INSERT INTO runs (run_id, session_id, mid_run, due_at, created_at, finished_at, record) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (run_id) DO UPDATE SET mid_run = excluded.mid_run, "
            "due_at = excluded.due_at, finished_at = excluded.finished_at, record = excluded.record",
            (run.run_id, run.session_id, run.mid_run, run.due_at, run.created_at, run.finished_at,
             run.model_dump_json()))

    async def due_run(self, now: float) -> Optional[StoredRun]:
        return self._run(
            "SELECT record FROM runs AS r WHERE due_at <= ? AND NOT EXISTS (SELECT 1 FROM runs AS o "
            "WHERE o.session_id = r.session_id AND o.mid_run = 1 AND o.run_id != r.run_id) "
            "ORDER BY due_at, created_at, rowid LIMIT 1", now)

    async def count_unfinished(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM runs WHERE finished_at IS NULL").fetchone()[0]

    async def lock_session(self, session_id: str) -> None:
        """Nothing to do: ``BEGIN IMMEDIATE`` lets one transaction at a time write the file."""

    async def delete_finished(self, before: float) -> int:
        self.db.execute("DELETE FROM documents WHERE kind = 'request' AND key IN "
                        "(SELECT run_id FROM runs WHERE finished_at < ?)", (before,))
        return self.db.execute("DELETE FROM runs WHERE finished_at < ?", (before,)).rowcount

    async def add_event(self, run_id: str, ordinal: int, event: str) -> None:
        self.db.execute("INSERT INTO events (run_id, ordinal, event) VALUES (?, ?, ?)", (run_id, ordinal, event))

    async def events(self, run_id: str, after: int) -> List[tuple[int, str]]:
        return self.db.execute("SELECT ordinal, event FROM events WHERE run_id = ? AND ordinal > ? ORDER BY ordinal",
                               (run_id, after)).fetchall()

    async def get_wait(self, token: str) -> Optional[StoredWait]:
        row = self.db.execute("SELECT record FROM waits WHERE token = ?", (token,)).fetchone()
        return None if row is None else StoredWait.model_validate_json(row[0])

    async def put_wait(self, wait: StoredWait) -> None:
        self.db.execute("INSERT INTO waits (token, run_id, created_at, record) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT (token) DO UPDATE SET record = excluded.record",
                        (wait.token, wait.run_id, wait.created_at, wait.model_dump_json()))

    async def waits(self, run_id: str) -> List[StoredWait]:
        rows = self.db.execute("SELECT record FROM waits WHERE run_id = ? ORDER BY created_at, rowid", (run_id,))
        return [StoredWait.model_validate_json(row[0]) for row in rows]

    async def get_document(self, kind: DocumentKind, key: str) -> Optional[str]:
        row = self.db.execute("SELECT value FROM documents WHERE kind = ? AND key = ?", (kind, key)).fetchone()
        return None if row is None else row[0]

    async def save_document(self, kind: DocumentKind, key: str, value: str) -> None:
        self.db.execute("INSERT INTO documents (kind, key, value) VALUES (?, ?, ?) "
                        "ON CONFLICT (kind, key) DO UPDATE SET value = excluded.value", (kind, key, value))

    def _run(self, sql: str, *parameters: Any) -> Optional[StoredRun]:
        row = self.db.execute(sql, parameters).fetchone()
        return None if row is None else StoredRun.model_validate_json(row[0])


def _complete(work: Awaitable[T]) -> T:
    """Run a coroutine that never suspends, as one over SQLite's blocking calls does, inside this thread."""
    coroutine = cast(Generator[Any, Any, T], work)
    try:
        coroutine.send(None)
    except StopIteration as done:
        return done.value
    coroutine.close()
    raise RuntimeError("a run storage transaction may only await its own methods")
