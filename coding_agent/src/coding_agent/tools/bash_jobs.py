from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from typing import Any

from coding_agent.config.credentials import scrubbed_subprocess_env
from coding_agent.tools.bash import decode_capped, stop_process_group
from core_harness import ChildTask, InboxItem

WAKE_TAIL_BYTES = 2048
JOB_STATUS = "background"
CLOSE_POLICIES = ("notify", "wake")


def log_tail(path: Path, cap: int) -> str:
    with path.open("rb") as handle:
        size = handle.seek(0, 2)
        handle.seek(max(size - cap, 0))
        return decode_capped(handle.read(), size > cap, cap)


class BashJobs:

    def __init__(self, log_dir: Path, *, max_seconds: int) -> None:
        self.log_dir = log_dir
        self.max_seconds = max_seconds
        self.harness: Any = None
        self.procs: dict[str, asyncio.subprocess.Process] = {}
        self.logs: dict[str, Path] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.stopped: set[str] = set()

    def bind(self, harness: Any) -> None:
        self.harness = harness

    def running(self) -> dict[str, int]:
        return {job_id: proc.pid for job_id, proc in self.procs.items() if proc.returncode is None}

    async def start(self, command: str, cwd: Path, *, on_close: str = "notify") -> str:
        if self.harness is None:
            return "error: background jobs need an agent harness"
        if on_close not in CLOSE_POLICIES:
            return f"error: on_close must be one of {', '.join(CLOSE_POLICIES)}"
        job_id = uuid.uuid4().hex[:12]
        self.log_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.log_dir / f"{job_id}.log"
        try:
            with log_path.open("wb") as log:
                proc = await asyncio.create_subprocess_shell(
                    command,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=log,
                    stderr=asyncio.subprocess.STDOUT,
                    cwd=cwd,
                    env=scrubbed_subprocess_env(),
                    start_new_session=True,
                )
        except OSError as exc:
            return f"error: failed to run command: {exc}"
        self.procs[job_id], self.logs[job_id] = proc, log_path
        wake = on_close == "wake"
        record = ChildTask(
            job_id, self.harness.agent_id, self.harness.current_session_id, f"bash:{command[:80]}", status=JOB_STATUS,
            wake=wake,
        )
        task = asyncio.create_task(self._watch(record, proc, log_path, wake=wake), name=f"bash-job:{job_id}")
        record.task = task
        self.tasks[job_id] = task
        self.harness.child_tasks[job_id] = record
        await asyncio.sleep(0)
        delivery = (
            "When it exits, its exit status and output tail are delivered and the session continues automatically."
            if wake
            else "Its exit status and output tail are delivered with your next turn after it exits."
        )
        return f"started background job {job_id}\nlog: {log_path}\n{delivery} Do not poll."

    def output(self, job_id: str, cap: int) -> str:
        if job_id not in self.procs:
            return f"error: unknown background job {job_id!r}"
        code = self.procs[job_id].returncode
        state = "running" if code is None else f"exit={code}"
        return f"job {job_id} {state}\n{log_tail(self.logs[job_id], cap)}".rstrip()

    async def stop(self, job_id: str) -> str:
        if job_id not in self.procs:
            return f"error: unknown background job {job_id!r}"
        self.stopped.add(job_id)
        if self.procs[job_id].returncode is None:
            await stop_process_group(self.procs[job_id])
        return f"stopped background job {job_id}"

    async def aclose(self) -> None:
        tasks = [task for task in self.tasks.values() if not task.done()]
        for job_id, task in self.tasks.items():
            proc = self.procs.get(job_id)
            if not task.done() and (proc is None or proc.returncode is None):
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for proc in self.procs.values():
            if proc.returncode is None:
                await stop_process_group(proc)
        self.tasks.clear()
        self.procs.clear()
        self.logs.clear()
        self.stopped.clear()

    async def _watch(
        self, record: ChildTask, proc: asyncio.subprocess.Process, log_path: Path, *, wake: bool
    ) -> None:
        started = time.monotonic()
        try:
            await asyncio.wait_for(proc.wait(), timeout=self.max_seconds)
            stopped = record.child_id in self.stopped
            outcome, status = ("stopped", "stopped") if stopped else ("exit", f"exit={proc.returncode}")
        except TimeoutError:
            await stop_process_group(proc)
            outcome, status = "timeout", f"timed out (max_background_seconds={self.max_seconds})"
        except asyncio.CancelledError:
            await stop_process_group(proc)
            record.status = "cancelled"
            await self._report(record, proc, log_path, started, "cancelled", "cancelled", wake=False)
            raise
        record.status = "completed"
        await self._report(record, proc, log_path, started, outcome, status, wake=wake and outcome != "stopped")

    async def _report(
        self,
        record: ChildTask,
        proc: asyncio.subprocess.Process,
        log_path: Path,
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
                    f"Last output:\n{log_tail(log_path, WAKE_TAIL_BYTES)}\nFull log: {log_path}"
                ),
                payload={
                    "status": outcome,
                    "exit_code": proc.returncode,
                    "elapsed_seconds": round(elapsed, 1),
                    "log_path": str(log_path),
                },
            )
        )
