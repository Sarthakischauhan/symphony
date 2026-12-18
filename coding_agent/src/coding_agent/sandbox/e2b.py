from __future__ import annotations

import asyncio
import os
import shlex
import time
from collections.abc import Awaitable, Callable, Coroutine, Iterator, Mapping, Sequence
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO, TypeVar

import httpx
from e2b import AsyncSandbox, CommandExitException, FileNotFoundException, FileType, SandboxException
from e2b.exceptions import AuthenticationException, ServiceBusyException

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

SANDBOX_HOME = Path("/home/user")
SANDBOX_WORKSPACE = SANDBOX_HOME / "workspace"
SANDBOX_JOBS = Path("/tmp/symphony-jobs")
RENEW_SECONDS = 60
MAX_READ_BYTES = 64 * 1024 * 1024
LINES_TIMEOUT_SECONDS = 60
BACKGROUND_LIMIT_SECONDS = 24 * 3600
KILL_GRACE_SECONDS = 10
T = TypeVar("T")
Connect = Callable[[str], Awaitable[AsyncSandbox]]


class SandboxError(OSError):
    pass


class E2BExecutor(Executor):
    isolated = True

    def __init__(
        self,
        sandbox: AsyncSandbox,
        connect: Connect,
        *,
        workspace: Path = SANDBOX_WORKSPACE,
        home: Path = SANDBOX_HOME,
        jobs_dir: Path = SANDBOX_JOBS,
    ) -> None:
        self.workspace = workspace
        self.home = home
        self.jobs_dir = jobs_dir
        self.sandbox_id = sandbox.sandbox_id
        self._sandbox = sandbox
        self._connect = connect
        self._renewed = time.time()
        self._renewing = asyncio.Lock()
        self._loop = asyncio.get_running_loop()

    def resolve(self, path: str) -> Path:
        if path == "~" or path.startswith("~/"):
            path = f"{self.home}{path[1:]}"
        return Path(os.path.normpath(self.workspace / path))

    def stat(self, path: Path) -> Entry | None:
        return self._block(self._stat(path))

    def list_dir(self, path: Path) -> list[Entry]:
        return self._block(self._list_dir(path))

    def read_file(self, path: Path) -> BinaryIO:
        return self._block(self._read_file(path))

    def write_file(self, path: Path, data: bytes) -> None:
        self._block(self._write_file(path, data))

    def stream_lines(self, argv: Sequence[str], cwd: Path, on_line: LineHandler) -> int | None:
        return self._block(self._stream_lines(argv, cwd, on_line))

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
        tail = OutputTail(max_output_bytes)

        def feed(text: str, stream: Stream) -> None:
            chunk = text.encode("utf-8")
            tail.feed(chunk)
            if on_output is not None:
                on_output(chunk, stream)

        process = await self._start(command, cwd, timeout_s + KILL_GRACE_SECONDS, env, feed)
        try:
            async with asyncio.timeout(timeout_s):
                return tail.result(await process.wait())
        except TimeoutError:
            await process.stop()
            return tail.result(None, timed_out=True)
        except asyncio.CancelledError:
            await process.stop()
            raise

    async def start_background(
        self, command: str, cwd: Path, log: Path, env: Mapping[str, str] | None = None
    ) -> E2BProcess:
        quoted = shlex.quote(str(log))
        made = await self.run(f"mkdir -p {shlex.quote(str(log.parent))} && : > {quoted}", cwd, 30)
        if made.exit_code != 0:
            raise SandboxError(f"cannot create {log}")
        redirected = f"exec > {quoted} 2>&1\n{command}"
        process = await self._start(redirected, cwd, BACKGROUND_LIMIT_SECONDS, env, None)
        process.log = log
        return process

    async def close(self) -> None:
        with _sandbox_errors():
            await self._sandbox.pause()

    async def live(self) -> AsyncSandbox:
        async with self._renewing:
            if time.time() - self._renewed >= RENEW_SECONDS:
                with _sandbox_errors():
                    self._sandbox = await self._connect(self.sandbox_id)
                self._renewed = time.time()
            return self._sandbox

    async def signal_group(self, pid: int) -> None:
        sandbox = await self.live()
        with _sandbox_errors():
            try:
                await sandbox.commands.run(
                    f"kill -TERM -- -{pid} && sleep 0.5; kill -KILL -- -{pid}", timeout=KILL_GRACE_SECONDS
                )
            except CommandExitException:
                return

    async def _start(
        self,
        command: str,
        cwd: Path,
        limit_s: float,
        env: Mapping[str, str] | None,
        feed: Callable[[str, Stream], None] | None,
    ) -> E2BProcess:
        sandbox = await self.live()
        wrapped = f"exec timeout --signal=KILL {limit_s:g} bash -c {shlex.quote(command)}"
        with _sandbox_errors():
            handle = await sandbox.commands.run(
                wrapped,
                background=True,
                cwd=str(cwd),
                envs=dict(env or {}),
                on_stdout=(lambda text: feed(text, "stdout")) if feed else None,
                on_stderr=(lambda text: feed(text, "stderr")) if feed else None,
                timeout=0,
                retain_output=False,
            )
        return E2BProcess(self, handle)

    async def _stat(self, path: Path) -> Entry | None:
        sandbox = await self.live()
        with _sandbox_errors():
            try:
                return _entry(await sandbox.files.get_info(str(path)))
            except FileNotFoundException:
                return None

    async def _list_dir(self, path: Path) -> list[Entry]:
        sandbox = await self.live()
        with _sandbox_errors():
            return sorted((_entry(info) for info in await sandbox.files.list(str(path))), key=lambda item: item.name)

    async def _read_file(self, path: Path) -> BinaryIO:
        entry = await self._stat(path)
        if entry is None:
            raise FileNotFoundError(f"file not found: {path}")
        if entry.size > MAX_READ_BYTES:
            raise SandboxError(f"file is larger than {MAX_READ_BYTES // (1024 * 1024)} MiB")
        sandbox = await self.live()
        with _sandbox_errors():
            return BytesIO(await sandbox.files.read(str(path), format="bytes"))

    async def _write_file(self, path: Path, data: bytes) -> None:
        sandbox = await self.live()
        with _sandbox_errors():
            await sandbox.files.write(str(path), data)

    async def _stream_lines(self, argv: Sequence[str], cwd: Path, on_line: LineHandler) -> int | None:
        stopped = asyncio.Event()
        pending = ""

        def feed(text: str, stream: Stream) -> None:
            nonlocal pending
            if stream == "stderr" or stopped.is_set():
                return
            *lines, pending = (pending + text).split("\n")
            for line in lines:
                if not on_line(line.rstrip("\r")):
                    stopped.set()
                    return

        process = await self._start(shlex.join(argv), cwd, LINES_TIMEOUT_SECONDS, None, feed)
        finished = asyncio.create_task(process.wait())
        halted = asyncio.create_task(stopped.wait())
        try:
            await asyncio.wait({finished, halted}, return_when=asyncio.FIRST_COMPLETED)
            if stopped.is_set():
                await process.stop()
                return None
            code = await finished
        finally:
            for task in (finished, halted):
                task.cancel()
            await asyncio.gather(finished, halted, return_exceptions=True)
        if pending and not on_line(pending):
            return None
        return code

    def _block(self, work: Coroutine[Any, Any, T]) -> T:
        try:
            on_loop = asyncio.get_running_loop() is self._loop
        except RuntimeError:
            on_loop = False
        if on_loop:
            work.close()
            raise RuntimeError("sandbox file access blocks; call it off the event loop")
        return asyncio.run_coroutine_threadsafe(work, self._loop).result()


class E2BProcess:
    log: Path

    def __init__(self, executor: E2BExecutor, handle: Any) -> None:
        self._executor = executor
        self._handle = handle
        self._returncode: int | None = None
        self._done = asyncio.create_task(self._finish())

    @property
    def pid(self) -> int:
        return self._handle.pid

    @property
    def returncode(self) -> int | None:
        return self._returncode

    async def wait(self) -> int:
        while not self._done.done():
            finished, _ = await asyncio.wait({self._done}, timeout=RENEW_SECONDS)
            if not finished:
                await self._executor.live()
        return self._done.result()

    async def stop(self) -> None:
        if self._done.done():
            return
        await self._executor.signal_group(self.pid)
        await asyncio.wait({self._done}, timeout=KILL_GRACE_SECONDS)

    async def tail(self, cap: int) -> str:
        command = f"tail -c {cap + 1} {shlex.quote(str(self.log))}"
        result = await self._executor.run(command, self._executor.workspace, 30, max_output_bytes=cap)
        if result.exit_code != 0:
            raise SandboxError(f"cannot read {self.log}")
        return decode_capped(result.output, result.truncated, cap)

    async def _finish(self) -> int:
        with _sandbox_errors():
            try:
                self._returncode = (await self._handle.wait()).exit_code
            except CommandExitException as exc:
                self._returncode = exc.exit_code
        return self._returncode


def _entry(info: Any) -> Entry:
    kind = info.symlink_target_type if info.type is FileType.SYMLINK else info.type
    kinds = {FileType.FILE: "file", FileType.DIR: "directory"}
    return Entry(info.name, kinds.get(kind, "other"), info.size)


@contextmanager
def _sandbox_errors() -> Iterator[None]:
    try:
        yield
    except FileNotFoundException as exc:
        raise FileNotFoundError(str(exc)) from exc
    except CommandExitException:
        raise
    except (SandboxException, AuthenticationException, ServiceBusyException, httpx.HTTPError) as exc:
        raise SandboxError(f"{type(exc).__name__}: {exc}") from exc
