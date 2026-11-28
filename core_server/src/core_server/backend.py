"""Built-in process-local RunBackend implementation."""

from __future__ import annotations

from typing import AsyncIterator

from core_harness import Answer, ControlPlaneEvent, CoreHarness, EventSink, HumanInteraction, Interrupt

from core_server.execution import RunExecutor
from core_server.models import RunSubmission
from core_server.runs import RunManager, RunRecord


class InProcessRunBackend:
    """Schedule requests as local asyncio tasks using an in-memory RunManager.

    It is also a ``RunControl``: it keeps each running harness so a question
    the run asks waits for ``answer`` and ``interrupt`` stops the turn.
    """

    def __init__(
        self,
        executor: RunExecutor,
        *,
        manager: RunManager | None = None,
    ) -> None:
        self.executor = executor
        self.manager = manager or RunManager()
        self._harnesses: dict[str, CoreHarness] = {}

    async def submit(self, submission: RunSubmission) -> RunRecord:
        async def execute(run_id: str, sink: EventSink) -> None:
            # Questions wait for a person, who replies through ``answer``.
            sink.interaction = HumanInteraction(sink)
            harness = self.executor.build(run_id, submission, sink)
            self._harnesses[run_id] = harness
            try:
                await self.executor.run(harness, run_id, submission)
            finally:
                del self._harnesses[run_id]

        return await self.manager.start(submission.context, execute)

    async def get(self, run_id: str) -> RunRecord:
        return await self.manager.get(run_id)

    async def events(
        self,
        run_id: str,
        *,
        after: int = 0,
    ) -> AsyncIterator[tuple[int, ControlPlaneEvent]]:
        async for event in self.manager.events(run_id, after=after):
            yield event

    async def cancel(self, run_id: str) -> RunRecord:
        return await self.manager.cancel(run_id)

    async def answer(self, run_id: str, request_id: str, value: str) -> bool:
        """Resolve the running harness's open question ``request_id`` with ``value``.

        False when the run is not running or no open question has that id,
        including one that was already answered.
        """
        harness = self._harnesses.get(run_id)
        return harness is not None and harness.submit(Answer(request_id=request_id, value=value))

    async def interrupt(self, run_id: str) -> bool:
        """Stop the run: the harness ``Interrupt`` op while it runs, a cancel while it is queued.

        False when the run has already finished.
        """
        harness = self._harnesses.get(run_id)
        if harness is not None:
            return harness.submit(Interrupt())
        record = await self.manager.get(run_id)
        if record.status != "queued":
            return False
        cancelled = await self.manager.cancel(run_id)
        return cancelled.status == "cancelled"

    async def shutdown(self) -> None:
        await self.manager.shutdown()


__all__ = ["InProcessRunBackend"]
