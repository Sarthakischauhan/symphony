from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, ClassVar, Literal, Protocol, TypeAlias

Stream: TypeAlias = Literal["stdout", "stderr"]
OutputHandler: TypeAlias = Callable[[bytes, Stream], None]
LineHandler: TypeAlias = Callable[[str], bool]
DEFAULT_OUTPUT_BYTES = 32_000


@dataclass(frozen=True)
class RunResult:
    exit_code: int | None
    output: bytes
    truncated: bool = False
    timed_out: bool = False


@dataclass(frozen=True)
class Entry:
    name: str
    kind: Literal["file", "directory", "other"]
    size: int


class BackgroundProcess(Protocol):
    log: Path

    @property
    def pid(self) -> int: ...

    @property
    def returncode(self) -> int | None: ...

    async def wait(self) -> int: ...

    async def stop(self) -> None: ...

    async def tail(self, cap: int) -> str: ...


class Executor(ABC):
    isolated: ClassVar[bool]
    workspace: Path
    home: Path
    jobs_dir: Path

    @abstractmethod
    def resolve(self, path: str) -> Path: ...

    @abstractmethod
    def stat(self, path: Path) -> Entry | None: ...

    @abstractmethod
    def list_dir(self, path: Path) -> list[Entry]: ...

    @abstractmethod
    def read_file(self, path: Path) -> BinaryIO: ...

    @abstractmethod
    def write_file(self, path: Path, data: bytes) -> None: ...

    @abstractmethod
    def stream_lines(self, argv: Sequence[str], cwd: Path, on_line: LineHandler) -> int | None: ...

    @abstractmethod
    async def run(
        self,
        command: str,
        cwd: Path,
        timeout_s: float,
        on_output: OutputHandler | None = None,
        env: Mapping[str, str] | None = None,
        *,
        max_output_bytes: int = DEFAULT_OUTPUT_BYTES,
    ) -> RunResult: ...

    @abstractmethod
    async def start_background(
        self, command: str, cwd: Path, log: Path, env: Mapping[str, str] | None = None
    ) -> BackgroundProcess: ...

    @abstractmethod
    async def close(self) -> None: ...


class OutputTail:
    def __init__(self, cap: int) -> None:
        self.cap = cap
        self.buffer = bytearray()
        self.truncated = False

    def feed(self, chunk: bytes) -> None:
        self.buffer.extend(chunk)
        if len(self.buffer) > self.cap:
            self.truncated = True
            del self.buffer[: -self.cap]

    def result(self, exit_code: int | None, *, timed_out: bool = False) -> RunResult:
        return RunResult(exit_code, bytes(self.buffer), self.truncated, timed_out)


def decode_capped(output: bytes, truncated: bool, cap: int) -> str:
    if truncated:
        index = 0
        while index < len(output) and output[index] & 0xC0 == 0x80:
            index += 1
        output = output[index:]
    text = output.decode("utf-8", errors="replace").rstrip()
    if not truncated:
        return text
    notice = f"...[earlier output truncated, showing last {cap} bytes]..."
    return f"{notice}\n{text}" if text else notice
