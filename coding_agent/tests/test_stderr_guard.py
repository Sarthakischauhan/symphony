"""fd 2 is kept off the terminal while a Textual app owns it, and restored after.

Each scenario runs in a subprocess because it rewires the process's own file
descriptors. The terminal is a pty, so no macOS or MallocStackLogging is needed:
the child writes to fd 2 exactly as libmalloc does. The app scenarios use ONE pty
as stdin, stdout and stderr, which is a real terminal: Textual draws the screen on
fd 2, so a guard that only silences fd 2 leaves the screen blank.
"""

from __future__ import annotations

import fcntl
import json
import os
import pty
import select
import struct
import subprocess
import sys
import termios
import textwrap
import time
from pathlib import Path

import pyte
import pytest

from coding_agent.tui.composer import PROMPT_PLACEHOLDER

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs a pty")

PRELUDE = textwrap.dedent(
    """
    import json, os, pty, select, subprocess, sys

    report = os.dup(1)
    master, slave = pty.openpty()

    def attach(fd):
        os.dup2(slave, fd)

    def seen():
        data = b""
        while select.select([master], [], [], 0.5)[0]:
            chunk = os.read(master, 4096)
            if not chunk:
                break
            data += chunk
        return data.decode(errors="replace")

    def child_write(text):
        code = f"import os; os.write(2, {text!r}.encode())"
        subprocess.run([sys.executable, "-c", code], check=True)

    def finish(**observed):
        os.write(report, json.dumps(observed).encode())
    """
)

GUARD_ON_TERMINAL = PRELUDE + textwrap.dedent(
    """
    from coding_agent.tui.stderr_guard import TerminalStderrGuard

    attach(1)
    attach(2)
    with TerminalStderrGuard() as guard:
        os.write(2, b"OWN-WRITE\\n")
        child_write("CHILD-WRITE\\n")
        sys.__stderr__.write("SCREEN-WRITE\\n")
        sys.__stderr__.flush()
        during = seen()
        active = guard.active
    os.write(2, b"AFTER-RESTORE\\n")
    finish(active=active, during=during, after=seen())
    """
)

STDERR_REDIRECTED = PRELUDE + textwrap.dedent(
    """
    from coding_agent.tui.stderr_guard import TerminalStderrGuard

    attach(1)
    read_end, write_end = os.pipe()
    os.dup2(write_end, 2)
    with TerminalStderrGuard() as guard:
        os.write(2, b"REDIRECTED\\n")
        active = guard.active
    os.close(write_end)
    os.dup2(report, 2)
    finish(active=active, piped=os.read(read_end, 4096).decode())
    """
)

RESTORED_AFTER_ERROR = PRELUDE + textwrap.dedent(
    """
    from coding_agent.tui.stderr_guard import TerminalStderrGuard

    attach(1)
    attach(2)
    try:
        with TerminalStderrGuard():
            raise RuntimeError("crash")
    except RuntimeError:
        pass
    os.write(2, b"AFTER-CRASH\\n")
    finish(after=seen())
    """
)

ROWS, COLS = 30, 100
LEAVE_ALT_SCREEN = b"\x1b[?1049l"

APP_SCRIPT = textwrap.dedent(
    """
    import json, os, subprocess, sys
    from coding_agent.tui.app import CodingAgentApp
    from coding_agent.tui.stderr_guard import run_guarded
    from textual.app import App

    workspace, report, mode = sys.argv[1:4]
    before = os.fstat(2)
    stderr_before = sys.__stderr__

    class Real(CodingAgentApp):
        def on_ready(self):
            self.set_timer(1.5, self.probe)

        def probe(self):
            os.write(2, b"OWN-WRITE-MARK\\n")
            code = "import os; os.write(2, b'CHILD-WRITE-MARK\\\\n')"
            subprocess.run([sys.executable, "-c", code], check=True)
            self.set_timer(0.5, self.exit)

    class Crashing(App[None]):
        def on_mount(self):
            raise RuntimeError("TRACEBACK-MARKER")

    app = Real(workspace=workspace) if mode == "real" else Crashing()
    run_guarded(app)
    after = os.fstat(2)
    json.dump(
        {
            "fd2_restored": (before.st_dev, before.st_ino) == (after.st_dev, after.st_ino),
            "stream_restored": sys.__stderr__ is stderr_before,
        },
        open(report, "w"),
    )
    """
)


def run_on_pty(mode: str, tmp_path: Path) -> tuple[bytes, dict[str, bool]]:
    """Run the app with one pty as stdin, stdout and stderr; return its output and report."""
    home, workspace, report = tmp_path / "home", tmp_path / "workspace", tmp_path / "report.json"
    home.mkdir()
    workspace.mkdir()
    env = {
        "HOME": str(home),
        "SYMPHONY_HOME": str(home / ".symphony"),
        "PATH": "/usr/bin:/bin",
        "TERM": "xterm-256color",
        "LANG": "C.UTF-8",
        "XAI_API_KEY": "not-a-real-key",
        "SYMPHONY_NO_UPDATE_CHECK": "1",
        "PYTHONPATH": ":".join(sys.path),
    }
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
    child = subprocess.Popen(
        [sys.executable, "-c", APP_SCRIPT, str(workspace), str(report), mode],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=env,
        start_new_session=True,
    )
    os.close(slave)
    output = b""
    deadline = time.monotonic() + 60
    try:
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.2)[0]:
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                output += chunk
            elif child.poll() is not None:
                break
        child.wait(timeout=10)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        os.close(master)
    assert child.returncode == 0, output.decode(errors="replace")
    return output, json.loads(report.read_text())


def screen_text(output: bytes) -> str:
    """What the terminal showed just before the app left the alternate screen."""
    screen = pyte.Screen(COLS, ROWS)
    pyte.Stream(screen).feed(output.split(LEAVE_ALT_SCREEN)[0].decode(errors="replace"))
    return "\n".join(screen.display)


def run_scenario(script: str, tmp_path) -> dict[str, object]:
    home = tmp_path / "home"
    home.mkdir()
    env = {
        "HOME": str(home),
        "SYMPHONY_HOME": str(home / ".symphony"),
        "PATH": "/usr/bin:/bin",
        "TERM": "xterm-256color",
    }
    done = subprocess.run(
        [sys.executable, "-c", script],
        env={**env, "PYTHONPATH": ":".join(sys.path)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_fd_2_writes_are_silenced_but_sys_stderr_dunder_reaches_the_terminal_then_restored(tmp_path) -> None:
    observed = run_scenario(GUARD_ON_TERMINAL, tmp_path)
    assert observed["active"] is True
    assert observed["during"] == "SCREEN-WRITE\r\n"
    assert "AFTER-RESTORE" in observed["after"]


def test_redirected_stderr_is_left_alone(tmp_path) -> None:
    observed = run_scenario(STDERR_REDIRECTED, tmp_path)
    assert observed["active"] is False
    assert observed["piped"] == "REDIRECTED\n"


def test_stderr_is_restored_when_the_app_crashes(tmp_path) -> None:
    assert "AFTER-CRASH" in run_scenario(RESTORED_AFTER_ERROR, tmp_path)["after"]


def test_the_app_still_paints_on_a_terminal_and_stray_writes_stay_off_it(tmp_path) -> None:
    output, report = run_on_pty("real", tmp_path)
    assert PROMPT_PLACEHOLDER in screen_text(output)
    assert b"OWN-WRITE-MARK" not in output
    assert b"CHILD-WRITE-MARK" not in output
    assert report == {"fd2_restored": True, "stream_restored": True}


def test_a_crash_traceback_is_visible_and_fd_2_is_restored(tmp_path) -> None:
    output, report = run_on_pty("crash", tmp_path)
    assert b"TRACEBACK-MARKER" in output
    assert report == {"fd2_restored": True, "stream_restored": True}
