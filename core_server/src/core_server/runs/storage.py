"""What a database has to provide to hold durable runs.

An adapter keeps four kinds of records and runs a function inside a transaction. It
knows nothing about leases, retries, timers or signals: ``RunStore`` decides all of
that, the same way for every database.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional, Protocol, TypeVar

from pydantic import BaseModel, Field

from core_server.models import RunContext, RunStatus, RunStatusResponse

T = TypeVar("T")
WaitKind = Literal["signal", "timer"]
WaitState = Literal["open", "received", "delivered", "closed"]
DocumentKind = Literal["request", "conversation", "checkpoint"]


class StoredRun(BaseModel):
    run_id: str
    session_id: str
    principal_id: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    status: RunStatus = "queued"
    reason: str = "start"
    input: Optional[str] = None
    error: Optional[str] = None
    attempts: int = 0
    mid_run: bool = False
    cancel_requested: bool = False
    due_at: Optional[float] = None
    owner: Optional[str] = None
    fence: int = 0
    last_event: int = 0
    created_at: float
    started_at: Optional[float] = None
    finished_at: Optional[float] = None

    @property
    def context(self) -> RunContext:
        return RunContext(session_id=self.session_id, principal_id=self.principal_id, metadata=self.metadata)

    def response(self) -> RunStatusResponse:
        return RunStatusResponse(
            run_id=self.run_id, session_id=self.session_id, status=self.status, created_at=self.created_at,
            started_at=self.started_at, finished_at=self.finished_at, error=self.error, attempts=self.attempts,
            next_run_at=self.due_at if self.status in {"queued", "waiting"} else None)


class StoredWait(BaseModel):
    token: str
    run_id: str
    name: str
    kind: WaitKind
    state: WaitState = "open"
    due_at: Optional[float] = None
    payload: Optional[str] = None
    created_at: float


class RunTransaction(Protocol):
    """Reads and writes of one transaction. ``put_*`` and ``save_document`` insert or replace."""

    async def get_run(self, run_id: str) -> Optional[StoredRun]: ...

    async def put_run(self, run: StoredRun) -> None: ...

    async def due_run(self, now: float) -> Optional[StoredRun]:
        """The run with the earliest ``due_at`` that is at most ``now``, then the earliest ``created_at``.

        Skip a run while another run of the same ``session_id`` has ``mid_run`` set.
        """

    async def count_unfinished(self) -> int:
        """How many runs have no ``finished_at``."""

    async def lock_session(self, session_id: str) -> None:
        """Make this transaction conflict with any other open one that locks the same session."""

    async def delete_finished(self, before: float) -> int:
        """Delete runs whose ``finished_at`` is earlier, with their events, waits and ``request`` document."""

    async def add_event(self, run_id: str, ordinal: int, event: str) -> None: ...

    async def events(self, run_id: str, after: int) -> List[tuple[int, str]]:
        """Events with an ordinal above ``after``, in order."""

    async def get_wait(self, token: str) -> Optional[StoredWait]: ...

    async def put_wait(self, wait: StoredWait) -> None: ...

    async def waits(self, run_id: str) -> List[StoredWait]:
        """All waits of a run, oldest first."""

    async def get_document(self, kind: DocumentKind, key: str) -> Optional[str]: ...

    async def save_document(self, kind: DocumentKind, key: str, value: str) -> None: ...


class RunStorage(Protocol):
    async def transaction(self, work: Callable[[RunTransaction], Awaitable[T]]) -> T:
        """Run ``work`` atomically and return its result. Roll back if it raises.

        Reads must see one consistent snapshot. When two transactions write the same
        record, or lock the same session, one must fail or wait; an adapter whose database
        reports a conflict runs ``work`` again. ``work`` only awaits methods of its transaction.
        """

    async def close(self) -> None: ...
