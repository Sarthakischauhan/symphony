"""Keep stray writes to file descriptor 2 off the terminal while a Textual app owns it.

Native code writes diagnostics straight to fd 2, bypassing Python and Textual. The
macOS allocator does it (``MallocStackLogging: can't turn off malloc stack logging
because it was not enabled.``), and so does any child process that inherits the tty.
Those bytes land in the middle of the screen. While the app runs, fd 2 therefore
points at ``/dev/null``; the real stderr is duplicated first and put back when the
app returns or raises.

Textual draws the screen by writing to ``sys.__stderr__``, which is fd 2, so the
screen has to move to the duplicate too. Textual's driver reads ``sys.__stderr__``
when it is created and offers no option, driver argument or environment variable to
choose another stream, so the guard rebinds ``sys.__stderr__`` to a stream on the
duplicate for as long as it is engaged. ``sys.stderr`` is left alone: Python-level
writes still reach fd 2 and are discarded instead of landing on the screen.

The guard only engages when stdout and stderr are the same terminal. Redirected
stderr (``2>log``) is left alone because it never reaches the screen.
"""

from __future__ import annotations

import os
import sys
from types import TracebackType
from typing import TextIO, TypeVar

from rich.console import Console
from textual.app import App

STDOUT = 1
STDERR = 2
ReturnT = TypeVar("ReturnT")


class TerminalStderrGuard:
    """Point fd 2 at /dev/null between ``__enter__`` and ``__exit__``.

    While engaged, ``sys.__stderr__`` writes to the real terminal and fd 2 does not.
    """

    def __init__(self) -> None:
        self._screen: TextIO | None = None
        self._original: TextIO | None = None
        self._terminal: Console | None = None

    @property
    def active(self) -> bool:
        return self._screen is not None

    def __enter__(self) -> TerminalStderrGuard:
        if self._screen is None and _stderr_is_stdout_terminal():
            screen = os.fdopen(os.dup(STDERR), "w", encoding="utf-8", errors="replace")
            try:
                devnull = os.open(os.devnull, os.O_WRONLY)
                try:
                    os.dup2(devnull, STDERR)
                finally:
                    os.close(devnull)
            except BaseException:
                screen.close()
                raise
            self._screen = screen
            self._original, sys.__stderr__ = sys.__stderr__, screen
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        screen, self._screen = self._screen, None
        original, self._original = self._original, None
        terminal, self._terminal = self._terminal, None
        if screen is None:
            return
        sys.__stderr__ = original
        try:
            os.dup2(screen.fileno(), STDERR)
        finally:
            screen.close()
            if terminal is not None:
                terminal.file.close()

    def terminal_console(self) -> Console:
        """A console on the real stderr, for output that must reach the user while guarded."""
        if self._screen is None:
            raise RuntimeError("terminal_console() needs an engaged guard")
        if self._terminal is None:
            stream = os.fdopen(os.dup(self._screen.fileno()), "w", encoding="utf-8", errors="replace")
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
