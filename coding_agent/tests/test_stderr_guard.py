
from __future__ import annotations

import json
import subprocess
import sys
import textwrap

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs a pty")

PRELUDE = textwrap.dedent(
    """
    import json, os, pty, select, subprocess, sys

    report = os.dup(1)
    master, slave = pty.openpty()

    def attach(fd):
        os.dup2(slave, fd)

    def seen():
        # Non-blocking: a crash traceback can fill the pty, and the writer
        # inside the app cannot finish until this side reads it.
        import fcntl
        flags = fcntl.fcntl(master, fcntl.F_GETFL)
        fcntl.fcntl(master, fcntl.F_SETFL, flags | os.O_NONBLOCK)
        data = b""
        try:
            while True:
                try:
                    chunk = os.read(master, 65536)
                except BlockingIOError:
                    break
                if not chunk:
                    break
                data += chunk
        finally:
            fcntl.fcntl(master, fcntl.F_SETFL, flags)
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

APP_RUN = PRELUDE + textwrap.dedent(
    """
    from textual.app import App
    from coding_agent.tui.stderr_guard import run_guarded

    class Quiet(App[str]):
        def on_mount(self):
            os.write(2, b"APP-OWN-WRITE\\n")
            child_write("APP-CHILD-WRITE\\n")
            self.exit("ok")

    class Crashing(App[str]):
        def on_mount(self):
            raise RuntimeError("TRACEBACK-MARKER")

    for fd in (0, 1, 2):
        attach(fd)
    os.environ["TERM"] = "xterm-256color"
    result = run_guarded(Quiet())
    quiet = seen()
    run_guarded(Crashing())
    crashed = seen()
    os.write(2, b"AFTER-APP\\n")
    finish(result=result, quiet=quiet, crashed=crashed, after=seen())
    """
)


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


def test_terminal_stderr_is_silenced_for_own_and_child_writes_then_restored(tmp_path) -> None:
    observed = run_scenario(GUARD_ON_TERMINAL, tmp_path)
    assert observed["active"] is True
    assert "OWN-WRITE" in observed["during"]
    assert "CHILD-WRITE" in observed["during"]
    assert "AFTER-RESTORE" in observed["after"]


def test_redirected_stderr_is_left_alone(tmp_path) -> None:
    observed = run_scenario(STDERR_REDIRECTED, tmp_path)
    assert observed["active"] is False
    assert observed["piped"] == "REDIRECTED\n"


def test_stderr_is_restored_when_the_app_crashes(tmp_path) -> None:
    assert "AFTER-CRASH" in run_scenario(RESTORED_AFTER_ERROR, tmp_path)["after"]


def test_run_guarded_silences_the_app_but_keeps_crash_tracebacks_visible(tmp_path) -> None:
    observed = run_scenario(APP_RUN, tmp_path)
    assert observed["result"] == "ok"
    assert "APP-OWN-WRITE" not in observed["quiet"]
    assert "APP-CHILD-WRITE" not in observed["quiet"]
    assert "TRACEBACK-MARKER" in observed["crashed"]
    assert "AFTER-APP" in observed["after"]
