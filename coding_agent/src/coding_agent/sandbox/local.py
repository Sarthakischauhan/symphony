from __future__ import annotations

import asyncio
import os
import signal
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import BinaryIO

from coding_agent.addons.persistence.jsonl import sessions_dir
from coding_agent.sandbox.executor import (
    DEFAULT_OUTPUT_BYTES,
    Entry,
    Executor,
    LineHandler,
    OutputHandler,
    OutputTail,
    RunResult,
    Stream,
    decode_capped,
)


class LocalExecutor(Executor):
    isolated = False

    def __init__(self, workspace: str | Path) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)

    @property
    def home(self) -> Path:
        return Path.home()

    @property
    def jobs_dir(self) -> Path:
        return sessions_dir() / "jobs"

    def resolve(self, path: str) -> Path:
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = self.workspace / candidate
        return candidate.resolve()

    def stat(self, path: Path) -> Entry | None:
        if not path.exists():
            return None
        return _entry(path)

    def list_dir(self, path: Path) -> list[Entry]:
        return [_entry(child) for child in sorted(path.iterdir(), key=lambda item: item.name) if child.exists()]

    def read_file(self, path: Path) -> BinaryIO:
        return path.open("rb")

    def write_file(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def stream_lines(self, argv: Sequence[str], cwd: Path, on_line: LineHandler) -> int | None:
        process = subprocess.Popen(
            list(argv), cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        stopped = False
        with process:
            for raw in process.stdout or ():
                if not on_line(raw.decode("utf-8", errors="replace").rstrip("\r\n")):
                    stopped = True
                    process.kill()
                    break
        return None if stopped else process.returncode

    async def run(
        self,
        command: str,
        cwd: Path,
        timeout_s: float,
        on_output: OutputHandler | None = None,
        env: Mapping[str, str] | None = None,
        *,
        max_output_bytes: int = DEFAULT_OUTPUT_BYTES,
    ) -> RunResult:
        proc = await asyncio.create_subprocess_shell(
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=_environment(env),
            start_new_session=True,
        )
        try:
            return await _stream_output(proc, timeout_s, max_output_bytes=max_output_bytes, on_output=on_output)
        except BaseException:
            await stop_process_group(proc)
            raise

    async def start_background(
        self, command: str, cwd: Path, log: Path, env: Mapping[str, str] | None = None
    ) -> LocalProcess:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("wb") as handle:
            proc = await asyncio.create_subprocess_shell(
                command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=handle,
                stderr=asyncio.subprocess.STDOUT,
                cwd=cwd,
                env=_environment(env),
                start_new_session=True,
            )
        return LocalProcess(proc, log)

    async def close(self) -> None:
        return None


class LocalProcess:
    def __init__(self, proc: asyncio.subprocess.Process, log: Path) -> None:
        self._proc = proc
        self.log = log

    @property
    def pid(self) -> int:
        return self._proc.pid

    @property
    def returncode(self) -> int | None:
        return self._proc.returncode

    async def wait(self) -> int:
        return await self._proc.wait()

    async def stop(self) -> None:
        await stop_process_group(self._proc)

    async def tail(self, cap: int) -> str:
        return log_tail(self.log, cap)


def log_tail(path: Path, cap: int) -> str:
    with path.open("rb") as handle:
        size = handle.seek(0, 2)
        handle.seek(max(size - cap, 0))
        return decode_capped(handle.read(), size > cap, cap)


async def stop_process_group(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break
        try:
            await asyncio.wait_for(proc.wait(), timeout=1.0)
            return
        except asyncio.TimeoutError:
            continue


def _entry(path: Path) -> Entry:
    kind = "file" if path.is_file() else "directory" if path.is_dir() else "other"
    return Entry(path.name, kind, path.stat().st_size)


def _environment(extra: Mapping[str, str] | None) -> dict[str, str] | None:
    return {**os.environ, **extra} if extra else None


async def _stream_output(
    proc: asyncio.subprocess.Process,
    timeout: float,
    *,
    max_output_bytes: int,
    on_output: OutputHandler | None = None,
) -> RunResult:
    tail = OutputTail(max_output_bytes)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    sources: dict[Stream, asyncio.StreamReader] = {}
    if proc.stdout is not None:
        sources["stdout"] = proc.stdout
    if proc.stderr is not None:
        sources["stderr"] = proc.stderr
    reads: dict[asyncio.Task[bytes], Stream] = {}

    def read(stream: Stream) -> None:
        reads[asyncio.ensure_future(sources[stream].read(4096))] = stream

    for name in sources:
        read(name)
    try:
        while reads:
            remaining = deadline - loop.time()
            if remaining <= 0:
                await stop_process_group(proc)
                return tail.result(None, timed_out=True)
            done, _pending = await asyncio.wait(reads, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                await stop_process_group(proc)
                return tail.result(None, timed_out=True)
            for task in done:
                stream = reads.pop(task)
                chunk = task.result()
                if not chunk:
                    continue
                if on_output is not None:
                    on_output(chunk, stream)
                tail.feed(chunk)
                read(stream)
    finally:
        for task in reads:
            task.cancel()

    remaining = deadline - loop.time()
    try:
        await asyncio.wait_for(proc.wait(), timeout=max(remaining, 0.01))
    except TimeoutError:
        await stop_process_group(proc)
        return tail.result(None, timed_out=True)
    return tail.result(proc.returncode)
