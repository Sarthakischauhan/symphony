"""Storage adapters for the durable run tests.

To run these tests against your own adapter, set ``SYMPHONY_RUN_STORAGE`` to
``module:factory``. The factory gets a path that names the database: calls with the
same path must open the same data, also from another process.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import importlib
import os
from pathlib import Path
from typing import Awaitable, Callable, List, Optional, TypeVar

from core_server import RunStorage, RunTransaction, SQLiteRunStorage, StoredRun, StoredWait

T = TypeVar("T")


def open_storage(path: Path) -> RunStorage:
    if chosen := os.environ.get("SYMPHONY_RUN_STORAGE"):
        module, factory = chosen.split(":")
        return getattr(importlib.import_module(module), factory)(path)
    return SQLiteRunStorage(path)


def postgres(path: Path) -> RunStorage:
    """A schema of its own for each path, in the database ``SYMPHONY_TEST_POSTGRES`` points to."""
    from core_server.runs.postgres import PostgresRunStorage

    schema = f"test_{hashlib.sha256(str(path).encode()).hexdigest()[:16]}"
    return PostgresRunStorage(os.environ["SYMPHONY_TEST_POSTGRES"], schema=schema, max_connections=4)


class MemoryRunStorage:
    """The smallest adapter: dictionaries, one transaction at a time, and a copy to roll back to."""

    def __init__(self) -> None:
        self.data = _Memory()
        self.lock = asyncio.Lock()

    async def transaction(self, work: Callable[[RunTransaction], Awaitable[T]]) -> T:
        async with self.lock:
            draft = copy.deepcopy(self.data)
            result = await work(draft)
            self.data = draft
            return result

    async def close(self) -> None: ...


class _Memory:
    def __init__(self) -> None:
        self.runs: dict[str, StoredRun] = {}
        self.log: dict[str, List[tuple[int, str]]] = {}
        self.waiting: dict[str, StoredWait] = {}
        self.documents: dict[tuple[str, str], str] = {}

    async def get_run(self, run_id: str) -> Optional[StoredRun]:
        return copy.deepcopy(self.runs.get(run_id))

    async def put_run(self, run: StoredRun) -> None:
        self.runs[run.run_id] = copy.deepcopy(run)

    async def due_run(self, now: float) -> Optional[StoredRun]:
        busy = {run.session_id: run.run_id for run in self.runs.values() if run.mid_run}
        due = [run for run in self.runs.values() if run.due_at is not None and run.due_at <= now
               and busy.get(run.session_id, run.run_id) == run.run_id]
        return copy.deepcopy(min(due, key=lambda run: (run.due_at, run.created_at), default=None))

    async def count_unfinished(self) -> int:
        return sum(run.finished_at is None for run in self.runs.values())

    async def lock_session(self, session_id: str) -> None: ...

    async def delete_finished(self, before: float) -> int:
        old = [run.run_id for run in self.runs.values() if run.finished_at is not None and run.finished_at < before]
        for run_id in old:
            del self.runs[run_id]
            self.log.pop(run_id, None)
            self.documents.pop(("request", run_id), None)
        self.waiting = {token: wait for token, wait in self.waiting.items() if wait.run_id not in old}
        return len(old)

    async def add_event(self, run_id: str, ordinal: int, event: str) -> None:
        self.log.setdefault(run_id, []).append((ordinal, event))

    async def events(self, run_id: str, after: int) -> List[tuple[int, str]]:
        return [row for row in self.log.get(run_id, []) if row[0] > after]

    async def get_wait(self, token: str) -> Optional[StoredWait]:
        return copy.deepcopy(self.waiting.get(token))

    async def put_wait(self, wait: StoredWait) -> None:
        self.waiting[wait.token] = copy.deepcopy(wait)

    async def waits(self, run_id: str) -> List[StoredWait]:
        return [copy.deepcopy(wait) for wait in self.waiting.values() if wait.run_id == run_id]

    async def get_document(self, kind: str, key: str) -> Optional[str]:
        return self.documents.get((kind, key))

    async def save_document(self, kind: str, key: str, value: str) -> None:
        self.documents[kind, key] = value
