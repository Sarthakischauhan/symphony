from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Collection, Iterator, List, Optional, Sequence, TypeVar

from core_harness.inbox import (
    Delivery,
    InboxConflict,
    InboxError,
    InboxItem,
    InboxOwnershipError,
    InboxStats,
    ItemState,
    PutResult,
    select_batch,
    validate_session_id,
)

from coding_agent.config.paths import symphony_dir

SCHEMA_VERSION = 2
LOCK_TIMEOUT_SECONDS = 5.0
DELIVERED_RETENTION_SECONDS = 30 * 24 * 3600
T = TypeVar("T")

_MIGRATIONS: tuple[tuple[str, ...], ...] = ((
    """CREATE TABLE inbox_items (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        id TEXT NOT NULL UNIQUE,
        session_id TEXT NOT NULL,
        item_key TEXT NOT NULL,
        kind TEXT NOT NULL,
        origin TEXT NOT NULL CHECK (origin IN ('user', 'automated')),
        wake INTEGER NOT NULL CHECK (wake IN (0, 1)),
        source_id TEXT NOT NULL,
        content TEXT NOT NULL,
        payload TEXT NOT NULL,
        digest TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('pending', 'claimed', 'delivered')),
        owner TEXT,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        UNIQUE (session_id, item_key)
    )""",
    "CREATE INDEX inbox_items_by_state ON inbox_items (session_id, state, sequence)",
), (
    "ALTER TABLE inbox_items ADD COLUMN delivery TEXT NOT NULL DEFAULT 'steer'"
    " CHECK (delivery IN ('steer', 'queue'))",
))
_ORDER = "ORDER BY origin != 'user', sequence"


def inbox_path() -> Path:
    return symphony_dir() / "inbox" / "inbox.sqlite3"


@contextmanager
def _transaction(connection: sqlite3.Connection) -> Iterator[None]:
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")


def _marks(ids: Sequence[str]) -> str:
    return ", ".join("?" for _ in ids)


def _item(row: sqlite3.Row) -> InboxItem:
    return InboxItem(id=row["id"], session_id=row["session_id"], key=row["item_key"], kind=row["kind"],
                     origin=row["origin"], wake=bool(row["wake"]), delivery=row["delivery"], source_id=row["source_id"],
                     content=json.loads(row["content"]), payload=json.loads(row["payload"]),
                     created_at=row["created_at"], sequence=row["sequence"], state=row["state"])


class SqliteInboxStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._connection: Optional[sqlite3.Connection] = None
        self._lock = threading.Lock()

    async def put(self, item: InboxItem) -> PutResult:
        return await self._run(self._put, item)

    async def claim(self, session_id: str, *, owner: str, limit: int, max_chars: int) -> List[InboxItem]:
        return await self._run(self._claim, validate_session_id(session_id), owner, limit, max_chars)

    async def claim_item(self, session_id: str, item_id: str, *, owner: str,
                         delivery: Optional[Delivery] = None) -> Optional[InboxItem]:
        return await self._run(self._claim_item, validate_session_id(session_id), item_id, owner, delivery)

    async def redirect(self, session_id: str, item_id: str, delivery: Delivery) -> bool:
        return await self._run(self._redirect, validate_session_id(session_id), item_id, delivery)

    async def withdraw(self, session_id: str, item_id: str) -> Optional[InboxItem]:
        return await self._run(self._withdraw, validate_session_id(session_id), item_id)

    async def transfer(self, session_id: str, item_id: str, target_session_id: str) -> bool:
        return await self._run(self._transfer, validate_session_id(session_id), item_id,
                               validate_session_id(target_session_id))

    async def acknowledge(self, session_id: str, *, owner: str, ids: Sequence[str]) -> None:
        await self._run(self._transition, validate_session_id(session_id), owner, list(ids), "delivered")

    async def release(self, session_id: str, *, owner: str, ids: Sequence[str]) -> None:
        await self._run(self._transition, validate_session_id(session_id), owner, list(ids), "pending")

    async def recover(self, session_id: str, *, owner: str, delivered: Collection[str]) -> int:
        return await self._run(self._recover, validate_session_id(session_id), set(delivered))

    async def stats(self, session_id: str) -> InboxStats:
        return await self._run(self._stats, validate_session_id(session_id))

    async def items(self, session_id: str, *, state: Optional[ItemState] = None,
                    limit: Optional[int] = None) -> List[InboxItem]:
        return await self._run(self._items, validate_session_id(session_id), state, limit)

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    async def _run(self, operation: Callable[..., T], *args: Any) -> T:
        return await asyncio.to_thread(self._locked, operation, *args)

    def _locked(self, operation: Callable[..., T], *args: Any) -> T:
        with self._lock:
            return operation(self._connect(), *args)

    def _connect(self) -> sqlite3.Connection:
        if self._connection is not None:
            return self._connection
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        os.close(os.open(self.path, os.O_CREAT | os.O_RDWR | os.__dict__.get("O_NOFOLLOW", 0), 0o600))
        connection = sqlite3.connect(self.path, timeout=LOCK_TIMEOUT_SECONDS, isolation_level=None,
                                     check_same_thread=False)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute(f"PRAGMA busy_timeout = {int(LOCK_TIMEOUT_SECONDS * 1000)}")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = FULL")
            self._migrate(connection)
            with _transaction(connection):
                connection.execute("DELETE FROM inbox_items WHERE state = 'delivered' AND updated_at < ?",
                                   (time.time() - DELIVERED_RETENTION_SECONDS,))
        except BaseException:
            connection.close()
            raise
        self._connection = connection
        return connection

    def _migrate(self, connection: sqlite3.Connection) -> None:
        with _transaction(connection):
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise InboxError(f"inbox database schema {version} is newer than this Symphony supports "
                                 f"({SCHEMA_VERSION})")
            for statements in _MIGRATIONS[version:]:
                for statement in statements:
                    connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _put(self, connection: sqlite3.Connection, item: InboxItem) -> PutResult:
        digest = item.digest()
        with _transaction(connection):
            existing = connection.execute("SELECT * FROM inbox_items WHERE session_id = ? AND item_key = ?",
                                          (item.session_id, item.key)).fetchone()
            if existing is not None:
                if existing["digest"] != digest:
                    raise InboxConflict(f"inbox key {item.key!r} was already used for different content")
                return PutResult(_item(existing), accepted=False)
            if connection.execute("SELECT 1 FROM inbox_items WHERE id = ?", (item.id,)).fetchone():
                raise InboxConflict(f"inbox item id {item.id!r} is already used")
            now = time.time()
            cursor = connection.execute(
                "INSERT INTO inbox_items (id, session_id, item_key, kind, origin, wake, delivery, source_id, content,"
                " payload, digest, state, owner, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending',"
                " NULL, ?, ?)",
                (item.id, item.session_id, item.key, item.kind, item.origin, int(item.wake), item.delivery, item.source_id,
                 json.dumps(item.content), json.dumps(item.payload, default=str), digest, item.created_at, now))
        return PutResult(item.model_copy(update={"sequence": cursor.lastrowid, "state": "pending"}), accepted=True)

    def _claim(self, connection: sqlite3.Connection, session_id: str, owner: str, limit: int,
               max_chars: int) -> List[InboxItem]:
        with _transaction(connection):
            rows = connection.execute(
                f"SELECT * FROM inbox_items WHERE session_id = ? AND state = 'pending'"
                f" AND origin = 'automated' {_ORDER} LIMIT ?",
                (session_id, limit)).fetchall()
            batch = select_batch([_item(row) for row in rows], limit=limit, max_chars=max_chars)
            now = time.time()
            connection.executemany("UPDATE inbox_items SET state = 'claimed', owner = ?, updated_at = ? WHERE id = ?",
                                   [(owner, now, item.id) for item in batch])
        return [item.model_copy(update={"state": "claimed"}) for item in batch]

    def _claim_item(self, connection: sqlite3.Connection, session_id: str, item_id: str,
                    owner: str, delivery: Optional[Delivery]) -> Optional[InboxItem]:
        with _transaction(connection):
            row = connection.execute("SELECT * FROM inbox_items WHERE session_id = ? AND id = ? AND state = 'pending'"
                                     " AND delivery = COALESCE(?, delivery)",
                                     (session_id, item_id, delivery)).fetchone()
            if row is None:
                return None
            connection.execute("UPDATE inbox_items SET state = 'claimed', owner = ?, updated_at = ? WHERE id = ?",
                               (owner, time.time(), item_id))
        return _item(row).model_copy(update={"state": "claimed"})

    def _redirect(self, connection: sqlite3.Connection, session_id: str, item_id: str, delivery: Delivery) -> bool:
        with _transaction(connection):
            cursor = connection.execute(
                "UPDATE inbox_items SET delivery = ?, updated_at = ?"
                " WHERE session_id = ? AND id = ? AND state = 'pending'",
                (delivery, time.time(), session_id, item_id))
        return cursor.rowcount == 1

    def _withdraw(self, connection: sqlite3.Connection, session_id: str, item_id: str) -> Optional[InboxItem]:
        with _transaction(connection):
            row = connection.execute("SELECT * FROM inbox_items WHERE session_id = ? AND id = ? AND state = 'pending'",
                                     (session_id, item_id)).fetchone()
            if row is not None:
                connection.execute("DELETE FROM inbox_items WHERE id = ?", (item_id,))
        return None if row is None else _item(row)

    def _transfer(self, connection: sqlite3.Connection, session_id: str, item_id: str,
                  target_session_id: str) -> bool:
        with _transaction(connection):
            cursor = connection.execute(
                "UPDATE inbox_items SET session_id = ?, updated_at = ?"
                " WHERE session_id = ? AND id = ? AND state = 'pending'",
                (target_session_id, time.time(), session_id, item_id))
        return cursor.rowcount == 1

    def _transition(self, connection: sqlite3.Connection, session_id: str, owner: str, ids: List[str],
                    state: ItemState) -> None:
        if not ids:
            return
        unique = sorted(set(ids))
        with _transaction(connection):
            owned = connection.execute(
                f"SELECT COUNT(*) FROM inbox_items WHERE session_id = ? AND state = 'claimed' AND owner = ?"
                f" AND id IN ({_marks(unique)})", (session_id, owner, *unique)).fetchone()[0]
            if owned != len(unique):
                raise InboxOwnershipError("inbox items are not claimed by this owner")
            connection.execute(f"UPDATE inbox_items SET state = ?, owner = NULL, updated_at = ?"
                               f" WHERE id IN ({_marks(unique)})", (state, time.time(), *unique))

    def _recover(self, connection: sqlite3.Connection, session_id: str, delivered: set[str]) -> int:
        with _transaction(connection):
            claimed = [row["id"] for row in connection.execute(
                "SELECT id FROM inbox_items WHERE session_id = ? AND state = 'claimed'", (session_id,))]
            now = time.time()
            connection.executemany("UPDATE inbox_items SET state = ?, owner = NULL, updated_at = ? WHERE id = ?",
                                   [("delivered" if item_id in delivered else "pending", now, item_id)
                                    for item_id in claimed])
        return sum(item_id not in delivered for item_id in claimed)

    def _stats(self, connection: sqlite3.Connection, session_id: str) -> InboxStats:
        row = connection.execute(
            "SELECT COALESCE(SUM(state = 'pending'), 0),"
            " COALESCE(SUM(state = 'pending' AND wake = 1 AND origin = 'automated'), 0),"
            " COALESCE(SUM(state = 'claimed'), 0), COALESCE(SUM(state = 'delivered'), 0)"
            " FROM inbox_items WHERE session_id = ?", (session_id,)).fetchone()
        return InboxStats(pending=row[0], waking=row[1], claimed=row[2], delivered=row[3])

    def _items(self, connection: sqlite3.Connection, session_id: str, state: Optional[ItemState],
               limit: Optional[int]) -> List[InboxItem]:
        query, parameters = "SELECT * FROM inbox_items WHERE session_id = ?", [session_id]
        if state is not None:
            query, parameters = query + " AND state = ?", [*parameters, state]
        query += f" {_ORDER}"
        if limit is not None:
            query, parameters = query + " LIMIT ?", [*parameters, limit]
        return [_item(row) for row in connection.execute(query, parameters)]
