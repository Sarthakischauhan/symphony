from __future__ import annotations

from typing import AsyncIterator, Protocol, runtime_checkable

from core_harness import ControlPlaneEvent
from core_server.models import RunContext, RunStatus, RunStatusResponse, RunSubmission


class RunState(Protocol):
    run_id: str
    context: RunContext
    status: RunStatus

    def response(self) -> RunStatusResponse: ...


class RunBackend(Protocol):
    async def submit(self, submission: RunSubmission) -> RunState: ...

    async def get(self, run_id: str) -> RunState: ...

    def events(self, run_id: str, *, after: int = 0) -> AsyncIterator[tuple[int, ControlPlaneEvent]]: ...

    async def cancel(self, run_id: str) -> RunState: ...

    async def shutdown(self) -> None: ...


@runtime_checkable
class RunControl(Protocol):
    async def answer(self, run_id: str, request_id: str, value: str) -> bool: ...

    async def interrupt(self, run_id: str) -> bool: ...


@runtime_checkable
class DurableControl(Protocol):
    """What a backend adds when its runs can start later and be continued from outside."""

    async def start(self) -> None: ...

    async def signal(self, token: str, payload: str) -> bool: ...


class RunCapacityError(Exception):
    pass


class RunNotFoundError(KeyError):
    pass
