
from __future__ import annotations

import os
import threading
from types import TracebackType
from typing import TypeVar

from rich.console import Console
from textual.app import App

STDOUT = 1
STDERR = 2
ReturnT = TypeVar("ReturnT")


class TerminalStderrGuard:
    def __init__(self) -> None:
        self._saved: int | None = None
        self._terminal: Console | None = None
        self._drain_read: int | None = None

    @property
    def active(self) -> bool:
        return self._saved is not None

    def __enter__(self) -> TerminalStderrGuard:
        if self._saved is None and _stderr_is_stdout_terminal():
            saved = os.dup(STDERR)
            try:
                os.dup2(STDOUT, STDERR)
            except BaseException:
                os.close(saved)
                raise
            self._saved = saved
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        saved, self._saved = self._saved, None
        terminal, self._terminal = self._terminal, None
        if saved is None:
            return
        try:
            os.dup2(saved, STDERR)
        finally:
            os.close(saved)
            if terminal is not None:
                terminal.file.close()
            if self._drain_read is not None:
                os.close(self._drain_read)
                self._drain_read = None

    def terminal_console(self) -> Console:
        if self._saved is None:
            raise RuntimeError("terminal_console() needs an engaged guard")
        if self._terminal is None:
            read, write = os.pipe()
            self._drain_read = read
            target = _nonblocking_terminal(self._saved)

            def drain() -> None:
                try:
                    while True:
                        try:
                            chunk = os.read(read, 65536)
                        except OSError:
                            return
                        if not chunk:
                            return
                        try:
                            os.write(target, chunk)
                        except (BlockingIOError, OSError):
                            continue
                finally:
                    os.close(target)

            threading.Thread(target=drain, name="stderr-guard-drain", daemon=True).start()
            stream = os.fdopen(write, "w", encoding="utf-8", errors="replace")
            self._terminal = Console(file=stream, markup=False, highlight=False)
        return self._terminal


def run_guarded(app: App[ReturnT]) -> ReturnT | None:
    with TerminalStderrGuard() as guard:
        if guard.active:
            app.error_console = guard.terminal_console()
        return app.run()


def _nonblocking_terminal(fd: int) -> int:
    try:
        return os.open(os.ttyname(fd), os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError:
        return os.dup(fd)


def _stderr_is_stdout_terminal() -> bool:
    if os.name == "nt" or not (os.isatty(STDOUT) and os.isatty(STDERR)):
        return False
    stdout, stderr = os.fstat(STDOUT), os.fstat(STDERR)
    return (stdout.st_dev, stdout.st_ino) == (stderr.st_dev, stderr.st_ino)


__all__ = ["TerminalStderrGuard", "run_guarded"]
