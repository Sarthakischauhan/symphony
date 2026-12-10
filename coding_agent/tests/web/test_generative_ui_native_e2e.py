"""Real loopback server and native terminal round-trips, without provider credentials.

Run: uv run pytest -q coding_agent/tests/web/test_generative_ui_native_e2e.py
Requires Node 24+ and `cd coding_agent/native-tui && npm ci`.
"""

import contextlib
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
WIDGET = {
    "id": "tuner",
    "title": "Rollout tuner",
    "blocks": [{"type": "stat", "label": "Cost", "value": "${{replicas * 38}}/mo", "tone": "success"}],
    "fields": [
        {"id": "replicas", "label": "Replicas", "type": "slider", "min": 1, "max": 10, "step": 1, "default": 3},
        {"id": "region", "label": "Region", "type": "segmented",
         "options": [{"label": "US", "value": "us"}, {"label": "EU", "value": "eu"}]},
    ],
    "actions": [{"id": "apply", "label": "Apply"}],
}


class Terminal:
    def __init__(self, process, master, registry):
        import pyte

        self.process, self.master, self.registry = process, master, registry
        self.screen = pyte.Screen(120, 40)
        self.stream = pyte.ByteStream(self.screen)
        self.output = bytearray()

    def text(self):
        return "\n".join(self.screen.display)

    def has_line(self, *parts):
        return any(all(part in line for part in parts) for line in self.screen.display)

    def write(self, data: bytes):
        os.write(self.master, data)

    def wait_for(self, predicate, description, timeout=25):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            if self.process.poll() is not None:
                break
            ready, _, _ = select.select([self.master], [], [], 0.1)
            if ready:
                try:
                    chunk = os.read(self.master, 65536)
                    self.output.extend(chunk)
                    self.stream.feed(chunk)
                except OSError:
                    break
        pytest.fail(f"Timed out waiting for {description}; exit={self.process.poll()}; screen:\n" + self.text()
                    + f"\nterminal tail={bytes(self.output[-2000:])!r}")


@contextlib.contextmanager
def native_terminal(tmp_path, monkeypatch, scripts):
    node = shutil.which("node")
    if not node or not (NATIVE / "node_modules").is_dir():
        pytest.skip("requires Node 24+ and native-tui npm dependencies")
    major = int(subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"], text=True))
    if major < 24:
        pytest.skip("native client requires Node 24+")

    registry = ScriptedRegistry(scripts)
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
    terminal = Terminal(process, master, registry)
    try:
        terminal.wait_for(lambda: bool(web.backend.sessions) and "Ask Symphony" in terminal.text(), "native composer")
        yield terminal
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


def submit(terminal: Terminal, prompt: str):
    terminal.write(prompt.encode())
    terminal.wait_for(lambda: prompt in terminal.text(), "prompt text")
    terminal.write(b"\r")


def tool_messages(registry):
    from core_ai.content import text_from_content

    return [text_from_content(m.content) for call in registry.calls for m in call if m.role == "tool"]


@pytest.mark.slow
@pytest.mark.skipif(os.name != "posix", reason="requires a Unix PTY")
def test_generated_form_round_trip_through_native_terminal(tmp_path, monkeypatch):
    with native_terminal(tmp_path, monkeypatch, {"make a form": [[("generative_ui", FORM)]]}) as terminal:
        submit(terminal, "make a form")
        terminal.wait_for(lambda: "waiting for you" in terminal.text(), "inline form widget")
        assert "Generative Ui" not in terminal.text()
        terminal.write(b"checkout")
        terminal.wait_for(lambda: terminal.has_line("Service name *", "▏checkout"), "service text")
        terminal.write(b"\t")
        terminal.wait_for(lambda: terminal.has_line("▌ Replicas *"), "slider focus")
        terminal.write(b"\x1b[C")
        terminal.wait_for(lambda: terminal.has_line("Replicas *", " 4   1–10"), "slider value 4")
        terminal.write(b"\x1b[13;5u")  # Kitty CSI-u Ctrl+Enter
        terminal.wait_for(lambda: tool_messages(terminal.registry), "tool result reaching the model")
        assert json.loads(tool_messages(terminal.registry)[-1]) == {"values": {"service": "checkout", "replicas": 4}}
        terminal.wait_for(lambda: "✓ submitted" in terminal.text(), "submitted widget")


@pytest.mark.slow
@pytest.mark.skipif(os.name != "posix", reason="requires a Unix PTY")
def test_live_widget_sends_actions_as_messages(tmp_path, monkeypatch):
    from core_ai.content import text_from_content

    with native_terminal(tmp_path, monkeypatch, {"show a widget": [[("widget", WIDGET)]]}) as terminal:
        submit(terminal, "show a widget")
        terminal.wait_for(lambda: "Rollout tuner" in terminal.text() and "$114/mo" in terminal.text(), "inline widget")
        terminal.wait_for(lambda: "all done" in terminal.text(), "run finished")
        terminal.write(b"\x0f")  # Ctrl+O
        terminal.wait_for(lambda: terminal.has_line("▌ Replicas *"), "widget focus")
        terminal.write(b"\x1b[C\x1b[C")
        terminal.wait_for(lambda: "$190/mo" in terminal.text(), "live expression")
        terminal.write(b"\x1b[B\x1b[C")
        terminal.wait_for(lambda: terminal.has_line("▌ Region"), "segment focus")
        terminal.write(b"\r")
        def widget_messages():
            return [text_from_content(m.content) for call in terminal.registry.calls for m in call
                    if m.role == "user" and text_from_content(m.content).startswith("[widget tuner]")]

        terminal.wait_for(widget_messages, "widget action reaching the model")
        assert widget_messages()[-1] == '[widget tuner] apply · Rollout tuner\n{"replicas":5,"region":"eu"}'
        terminal.wait_for(lambda: "[widget tuner] apply" in terminal.text(), "widget message in the transcript")
