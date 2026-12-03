"""Keep stray writes to file descriptor 2 off the terminal while a Textual app owns it.

Native code writes diagnostics straight to fd 2, bypassing Python and Textual. The
macOS allocator does it (``MallocStackLogging: can't turn off malloc stack logging
because it was not enabled.``), and so does any child process that inherits the tty.
Those bytes land in the middle of the screen. While the app runs, fd 2 therefore
points at ``/dev/null``; the real stderr is duplicated first and put back when the
app returns or raises.

The guard only engages when stdout and stderr are the same terminal. Redirected
stderr (``2>log``) is left alone because it never reaches the screen.
"""

from __future__ import annotations

import os
from types import TracebackType
from typing import TypeVar

from rich.console import Console
from textual.app import App

STDOUT = 1
STDERR = 2
ReturnT = TypeVar("ReturnT")


class TerminalStderrGuard:
    """Point fd 2 at /dev/null between ``__enter__`` and ``__exit__``."""

    def __init__(self) -> None:
        self._saved: int | None = None
        self._terminal: Console | None = None

    @property
    def active(self) -> bool:
        return self._saved is not None

    def __enter__(self) -> TerminalStderrGuard:
        if self._saved is None and _stderr_is_stdout_terminal():
            saved = os.dup(STDERR)
            try:
                devnull = os.open(os.devnull, os.O_WRONLY)
                try:
                    os.dup2(devnull, STDERR)
                finally:
                    os.close(devnull)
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

    def terminal_console(self) -> Console:
        """A console on the real stderr, for output that must reach the user while guarded."""
        if self._saved is None:
            raise RuntimeError("terminal_console() needs an engaged guard")
        if self._terminal is None:
            stream = os.fdopen(os.dup(self._saved), "w", encoding="utf-8", errors="replace")
            self._terminal = Console(file=stream, markup=False, highlight=False)
        return self._terminal


def run_guarded(app: App[ReturnT]) -> ReturnT | None:
    """``app.run()`` with fd 2 guarded, restoring it however the app ends.

    Textual prints a crash traceback from inside ``run()``, after it has left the
    alternate screen but before this function unwinds. That output goes through
    ``app.error_console``, which is pointed at the real stderr so it is not lost.
    """
    with TerminalStderrGuard() as guard:
        if guard.active:
            app.error_console = guard.terminal_console()
        return app.run()


def _stderr_is_stdout_terminal() -> bool:
    if os.name == "nt" or not (os.isatty(STDOUT) and os.isatty(STDERR)):
        return False
    stdout, stderr = os.fstat(STDOUT), os.fstat(STDERR)
    return (stdout.st_dev, stdout.st_ino) == (stderr.st_dev, stderr.st_ino)


__all__ = ["TerminalStderrGuard", "run_guarded"]
