"""Stray fd-2 writes must not reach the terminal Textual paints on."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pty = pytest.importorskip("pty")

CHILD = textwrap.dedent(
    """
    import os, sys, subprocess
    from pathlib import Path
    from coding_agent.tui.app import stray_stderr_to_log

    with stray_stderr_to_log(Path(sys.argv[1])):
        # What libmalloc does: a forked child writes to fd 2 before it execs.
        pid = os.fork()
        if pid == 0:
            os.write(2, b"python3(1) MallocStackLogging: stray\\n")
            os._exit(0)
        os.waitpid(pid, 0)
        subprocess.run([sys.executable, "-c", "import os; os.write(2, b'inherited stray\\\\n')"])
        sys.__stderr__.write("painted\\n")
        sys.__stderr__.flush()
    sys.stderr.write("after\\n")
    sys.stderr.flush()
    """
)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_stray_fd2_writes_go_to_log_not_terminal(tmp_path: Path) -> None:
    log = tmp_path / "logs" / "tui-stderr.log"
    master, slave = pty.openpty()
    try:
        proc = subprocess.Popen(
            [sys.executable, "-c", CHILD, str(log)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=slave,
        )
        os.close(slave)
        chunks = []
        while True:
            try:
                data = os.read(master, 4096)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)
        assert proc.wait(timeout=30) == 0
    finally:
        os.close(master)
    terminal = b"".join(chunks).decode()
    assert "painted" in terminal and "after" in terminal
    assert "stray" not in terminal
    logged = log.read_text()
    assert "MallocStackLogging: stray" in logged and "inherited stray" in logged


def test_non_tty_stderr_is_left_alone(tmp_path: Path) -> None:
    from coding_agent.tui.app import stray_stderr_to_log

    before = sys.__stderr__
    with stray_stderr_to_log(tmp_path / "x.log"):
        assert sys.__stderr__ is before
    assert not (tmp_path / "x.log").exists()
