"""Start ``mcp_fixture_server.py`` on stdio, SSE and streamable HTTP for tests."""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

FIXTURE = Path(__file__).with_name("mcp_fixture_server.py")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def stdio_server(**extra: object) -> dict:
    return {"command": sys.executable, "args": [str(FIXTURE), "stdio"], **extra}


@contextmanager
def serving(mode: str, *extra: str) -> Iterator[int]:
    """Run the fixture over ``sse``, ``http`` or ``oauth`` and yield its port."""
    port = free_port()
    process = subprocess.Popen(
        [sys.executable, str(FIXTURE), mode, str(port), *extra],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"fixture server ({mode}) exited with {process.returncode}")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError(f"fixture server ({mode}) did not listen on {port}")
        yield port
    finally:
        process.terminate()
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            process.kill()
