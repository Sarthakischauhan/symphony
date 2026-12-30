from __future__ import annotations

import logging
from typing import AsyncIterator

from core_harness import (
    Answer,
    ControlPlaneEvent,
    CoreHarness,
    EventSink,
    HarnessCancelled,
    HarnessLimitExceeded,
    HumanInteraction,
    Interrupt,
)
from core_server.config import ServerConfig
from core_server.models import RunSubmission
from core_server.runs.manager import RunManager, RunRecord

logger = logging.getLogger(__name__)


class RunExecutor:
    def __init__(self, config: ServerConfig) -> None:
        self.config = config

    def build(self, run_id: str, submission: RunSubmission, sink: EventSink, *,
              config: ServerConfig | None = None) -> CoreHarness:
        config, request, context = config or self.config, submission.request, submission.context
        return CoreHarness(
            registry=config.registry, model_id=request.model_id or config.model_id,
            system_prompt=config.system_prompt, config=config.to_harness_config(),
            reasoning_effort=request.reasoning_effort or config.reasoning_effort, tools=list(config.tools),
            sink=sink, session_id=context.session_id, agent_id=run_id,
            addons=config.addons_for_run(context) or None,
        )

    async def run(self, harness: CoreHarness, run_id: str, submission: RunSubmission) -> None:
        try:
            await harness.run(submission.request.message, conversation=submission.request.conversation,
                              session_id=submission.context.session_id)
        except HarnessCancelled:
            logger.info("Harness run %s cancelled", run_id)
        except HarnessLimitExceeded as exc:
            logger.warning("Harness run %s limit exceeded: %s", run_id, exc)
        except Exception:
            logger.exception("Harness run %s failed", run_id)


class InProcessRunBackend:
    def __init__(self, executor: RunExecutor, *, manager: RunManager | None = None) -> None:
        self.executor = executor
        self.manager = manager or RunManager()
        self._harnesses: dict[str, CoreHarness] = {}

    async def submit(self, submission: RunSubmission) -> RunRecord:
        async def execute(run_id: str, sink: EventSink) -> None:
            sink.interaction = HumanInteraction(sink)
            harness = self._harnesses[run_id] = self.executor.build(run_id, submission, sink)
            try:
                await self.executor.run(harness, run_id, submission)
            finally:
                del self._harnesses[run_id]

        return await self.manager.start(submission.context, execute)

    async def get(self, run_id: str) -> RunRecord:
        return await self.manager.get(run_id)

    async def events(self, run_id: str, *, after: int = 0) -> AsyncIterator[tuple[int, ControlPlaneEvent]]:
        async for event in self.manager.events(run_id, after=after):
            yield event

    async def cancel(self, run_id: str) -> RunRecord:
        return await self.manager.cancel(run_id)

    async def answer(self, run_id: str, request_id: str, value: str) -> bool:
        harness = self._harnesses.get(run_id)
        return harness is not None and harness.submit(Answer(request_id=request_id, value=value))

    async def interrupt(self, run_id: str) -> bool:
        harness = self._harnesses.get(run_id)
        if harness is not None:
            return harness.submit(Interrupt())
        if (await self.manager.get(run_id)).status != "queued":
            return False
        return (await self.manager.cancel(run_id)).status == "cancelled"

    async def shutdown(self) -> None:
        await self.manager.shutdown()
