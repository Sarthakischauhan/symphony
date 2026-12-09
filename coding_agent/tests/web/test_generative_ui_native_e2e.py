"""Real loopback server and native terminal round-trip, without provider credentials.

Run: uv run pytest -q coding_agent/tests/web/test_generative_ui_native_e2e.py
Requires Node 24+ and `cd coding_agent/native-tui && npm ci`.
"""

import fcntl
import json
import os
import pty
import select
import shutil
import signal
import struct
import subprocess
import termios
import time
from pathlib import Path

import core_ai
import pytest

from scripted_registry import ScriptedRegistry
from web_harness import Web


NATIVE = Path(__file__).resolve().parents[2] / "native-tui"
FORM = {
    "title": "Deployment details",
    "description": "Configure the rollout",
    "fields": [
        {"id": "service", "label": "Service name", "type": "text"},
        {"id": "replicas", "label": "Replicas", "type": "slider", "min": 1, "max": 10, "step": 1, "default": 3},
    ],
}


@pytest.mark.slow
@pytest.mark.skipif(os.name != "posix", reason="requires a Unix PTY")
def test_generated_form_round_trip_through_native_terminal(tmp_path, monkeypatch):
    node = shutil.which("node")
    if not node or not (NATIVE / "node_modules").is_dir():
        pytest.skip("requires Node 24+ and native-tui npm dependencies")
    major = int(subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"], text=True))
    if major < 24:
        pytest.skip("native client requires Node 24+")

    registry = ScriptedRegistry({"make a form": [[("generative_ui", FORM)]]})
    registry.namespaces = lambda: ["fake"]
    monkeypatch.setattr(core_ai, "build_default_registry", lambda: registry)
    monkeypatch.setattr(core_ai, "default_model_id", lambda registry, model: "fake:test")
    monkeypatch.setattr(core_ai, "has_configured_provider", lambda: True)
    import coding_agent.web.server as server_module

    monkeypatch.setattr(server_module, "build_default_registry", lambda: registry)
    monkeypatch.setattr(server_module, "default_model", lambda registry, model: "fake:test")
    web = Web(tmp_path, None, model="fake:test")
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    home = tmp_path / "pty-home"
    home.mkdir()
    env = {**os.environ, "HOME": str(home), "SYMPHONY_HOME": str(home / ".symphony"),
           "TERM": "xterm-256color", "SYMPHONY_SERVER_URL": web.origin,
           "SYMPHONY_SERVER_TOKEN": web.token, "SYMPHONY_TUI_MODEL": "fake:test"}
    process = subprocess.Popen([node, str(NATIVE / "src/main.ts")], stdin=slave, stdout=slave, stderr=slave,
                               env=env, cwd=NATIVE, start_new_session=True)
    os.close(slave)
    output = bytearray()
    import pyte
    screen = pyte.Screen(120, 40)
    stream = pyte.ByteStream(screen)

    def wait_for(predicate, description, timeout=25):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            if process.poll() is not None:
                break
            ready, _, _ = select.select([master], [], [], 0.1)
            if ready:
                try:
                    chunk = os.read(master, 65536)
                    output.extend(chunk)
                    stream.feed(chunk)
                except OSError:
                    break
        pytest.fail(f"Timed out waiting for {description}; exit={process.poll()}; screen:\n" + "\n".join(screen.display) + f"\nterminal tail={bytes(output[-2000:])!r}")

    try:
        # Submit through the client so it tracks the run used to answer the form.
        wait_for(lambda: bool(web.backend.sessions) and "Ask Symphony" in "\n".join(screen.display), "native composer")
        os.write(master, b"make a form")
        wait_for(lambda: "make a form" in "\n".join(screen.display), "prompt text")
        os.write(master, b"\r")
        wait_for(lambda: "Ctrl+Enter submit" in "\n".join(screen.display), "interactive form")
        os.write(master, b"checkout")
        wait_for(lambda: "Service name *: checkout" in "\n".join(screen.display), "service text")
        os.write(master, b"\t")
        # Selection uses a distinct background; wait for its rendered change.
        wait_for(lambda: any("Replicas *:" in line and screen.buffer[y][6].bg == "262626"
                             for y, line in enumerate(screen.display)), "slider selection")
        os.write(master, b"\x1b[C")  # increment slider from 3 to 4
        wait_for(lambda: any("Replicas *:" in line and "  4  (1–10)" in line
                             for line in screen.display), "slider value 4")
        os.write(master, b"\x1b[13;5u")  # Kitty CSI-u Ctrl+Enter
        wait_for(lambda: any(m.role == "tool" for call in registry.calls for m in call),
                 "tool result reaching the model")
        tool_messages = [m for call in registry.calls for m in call if m.role == "tool"]
        from core_ai.content import text_from_content

        assert json.loads(text_from_content(tool_messages[-1].content)) == {"values": {"service": "checkout", "replicas": 4}}
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
        os.close(master)
        web.close()
