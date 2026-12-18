from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from typing import Any

from coding_agent.sandbox.executor import BackgroundProcess, Executor
from coding_agent.sandbox.local import LocalExecutor
from core_harness import ChildTask, InboxItem

WAKE_TAIL_BYTES = 2048
# A distinct status keeps jobs out of the running-subagent concurrency count.
JOB_STATUS = "background"
CLOSE_POLICIES = ("notify", "wake")


class BashJobs:
    """Registry of background processes, owned by ``CodingAgent``, bound to its harness."""

    def __init__(self, log_dir: Path, *, max_seconds: int, executor: Executor | None = None) -> None:
        self.log_dir = log_dir
        self.max_seconds = max_seconds
        self.executor = executor
        self.harness: Any = None
        self.procs: dict[str, BackgroundProcess] = {}
        self.logs: dict[str, Path] = {}
        self.stopped: set[str] = set()

    def bind(self, harness: Any) -> None:
        self.harness = harness

    def running(self) -> dict[str, int]:
        """Live jobs as ``{job_id: pid}``; the pid is also the job's process-group id."""
        return {job_id: proc.pid for job_id, proc in self.procs.items() if proc.returncode is None}

    async def start(self, command: str, cwd: Path, *, on_close: str = "notify") -> str:
        if self.harness is None:
            return "error: background jobs need an agent harness"
        if on_close not in CLOSE_POLICIES:
            return f"error: on_close must be one of {', '.join(CLOSE_POLICIES)}"
        job_id = uuid.uuid4().hex[:12]
        log_path = self.log_dir / f"{job_id}.log"
        executor = self.executor or LocalExecutor(cwd)
        try:
            proc = await executor.start_background(command, cwd, log_path)
        except OSError as exc:
            return f"error: failed to run command: {exc}"
        self.procs[job_id], self.logs[job_id] = proc, log_path
        record = ChildTask(
            job_id, self.harness.agent_id, self.harness.current_session_id, f"bash:{command[:80]}", status=JOB_STATUS
        )
        wake = on_close == "wake"
        record.task = asyncio.create_task(self._watch(record, proc, wake=wake), name=f"bash-job:{job_id}")
        self.harness.child_tasks[job_id] = record
        await asyncio.sleep(0)  # enter the watcher so a cancel always reaches its cleanup
        delivery = (
            "When it exits, its exit status and output tail are delivered and the session continues automatically."
            if wake
            else "Its exit status and output tail are delivered with your next turn after it exits."
        )
        return f"started background job {job_id}\nlog: {log_path}\n{delivery} Do not poll."

    async def output(self, job_id: str, cap: int) -> str:
        if job_id not in self.procs:
            return f"error: unknown background job {job_id!r}"
        code = self.procs[job_id].returncode
        state = "running" if code is None else f"exit={code}"
        return f"job {job_id} {state}\n{await self._tail(self.procs[job_id], cap)}".rstrip()

    async def stop(self, job_id: str) -> str:
        if job_id not in self.procs:
            return f"error: unknown background job {job_id!r}"
        self.stopped.add(job_id)
        await self.procs[job_id].stop()
        return f"stopped background job {job_id}"

    async def _watch(self, record: ChildTask, proc: BackgroundProcess, *, wake: bool) -> None:
        started = time.monotonic()
        try:
            await asyncio.wait_for(proc.wait(), timeout=self.max_seconds)
            stopped = record.child_id in self.stopped
            outcome, status = ("stopped", "stopped") if stopped else ("exit", f"exit={proc.returncode}")
        except TimeoutError:
            await proc.stop()
            outcome, status = "timeout", f"timed out (max_background_seconds={self.max_seconds})"
        except asyncio.CancelledError:
            await proc.stop()
            record.status = "cancelled"
            await self._report(record, proc, started, "cancelled", "cancelled", wake=False)
            raise
        except OSError as exc:
            outcome, status = "lost", f"lost contact ({exc})"
        record.status = "completed"
        await self._report(record, proc, started, outcome, status, wake=wake and outcome != "stopped")

    async def _tail(self, proc: BackgroundProcess, cap: int) -> str:
        try:
            return await proc.tail(cap)
        except OSError as exc:
            return f"(log unavailable: {exc})"

    async def _report(
        self,
        record: ChildTask,
        proc: BackgroundProcess,
        started: float,
        outcome: str,
        status: str,
        *,
        wake: bool,
    ) -> None:
        elapsed = time.monotonic() - started
        await self.harness.inbox.post(
            InboxItem(
                session_id=record.session_id,
                kind="job",
                source_id=record.child_id,
                key=f"job:{record.child_id}:closed",
                wake=wake,
                content=(
                    f"Background job {record.child_id} {status} after {elapsed:.1f}s. "
                    f"Last output:\n{await self._tail(proc, WAKE_TAIL_BYTES)}\nFull log: {proc.log}"
                ),
                payload={
                    "status": outcome,
                    "exit_code": proc.returncode,
                    "elapsed_seconds": round(elapsed, 1),
                    "log_path": str(proc.log),
                },
            )
        )
