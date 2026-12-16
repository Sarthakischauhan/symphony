"""The native client in a real terminal, against a loopback model: scrolling, thoughts, the tool
drawer, subagents, images, selection, Mermaid and modal scrolling.

Run: uv run pytest -q coding_agent/tests/web/test_native_client_e2e.py
Needs a native client (`cd coding_agent/native-tui && npm ci`, plus `npm run build` for the
compiled one). The model is a local OpenAI-compatible server in this process; nothing leaves the
machine.
"""

import asyncio
import fcntl
import json
import os
import pty
import select
import struct
import subprocess
import sys
import termios
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from core_ai.models.registry import ModelCatalog, list_models, register_model
from core_ai.models.types import ModelInfo

from coding_agent.serve import client_command
from web_harness import Web

pytestmark = pytest.mark.slow

COLUMNS, ROWS = 112, 40
ESC, ENTER = b"\x1b", b"\r"
LONG = (
    "Here is a long paragraph with ordinary words that should wrap at word boundaries rather than in the "
    "middle of a word.\n\n## A heading\n\n- a bullet item long enough to wrap onto a second line when narrow\n"
    "- `inline code`\n\n```python\ndef f(x):\n    return x * 2\n```\n\n| col a | col b |\n|---|---|\n"
    "| one | a long cell |\n"
)


def chunk(delta, finish=None):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def tool_call(name, args, call_id):
    args = {**args, "activity": {"verb": "Doing", "reason": name}}
    return [
        chunk({"tool_calls": [{"index": 0, "id": call_id, "type": "function",
                               "function": {"name": name, "arguments": json.dumps(args)}}]}),
        chunk({}, "tool_calls"),
    ]


def text_of(message):
    content = message.get("content")
    if isinstance(content, str):
        return content
    return " ".join(part.get("text", "") for part in (content or []) if isinstance(part, dict))


class Model(BaseHTTPRequestHandler):
    """Answers each prompt the scenario sends; counts calls so a step knows its turn ran."""

    calls = 0
    image_reached_model = None

    def log_message(self, *args):
        pass

    def do_GET(self):
        body = json.dumps({"data": [{"id": "web-test"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).calls += 1
        messages = request.get("messages", [])
        last = messages[-1] if messages else {}
        content = text_of(last)
        recent_users = [m for m in messages[-2:] if m.get("role") == "user"]
        if last.get("role") == "tool":
            asked = next((text_of(m) for m in reversed(messages) if m.get("role") == "user"), "")
            reply = {"bash": "Ran it.", "spawn": "Child done.", "spawn painter": "Child shown."}.get(asked.strip(), "Done.")
            chunks = [chunk({"content": reply}), chunk({}, "stop")]
        elif content.startswith("long"):
            chunks = [chunk({"content": LONG}), chunk({}, "stop")]
        elif content == "slow":
            self.stream_slowly()
            return
        elif content == "think":
            chunks = [chunk({"reasoning_content": part})
                      for part in ["**Considering** the request", " and the files", ".\n\n- first point"]]
            chunks += [chunk({"content": "Thought it through."}), chunk({}, "stop")]
        elif content == "bash":
            chunks = tool_call("bash", {"command": "echo hi && echo there"}, f"b{time.time_ns()}")
        elif content == "spawn":
            chunks = tool_call("spawn_agent", {"prompt": "count the files", "label": "counter"}, f"s{time.time_ns()}")
        elif content == "spawn painter":
            chunks = tool_call("spawn_agent", {"prompt": "show the costs", "label": "painter"}, f"p{time.time_ns()}")
        elif content == "show the costs":
            spec = {"root": "cost", "elements": {"cost": {"type": "Stat", "props": {"label": "Monthly cost", "value": "$114/mo"},
                                                          "children": []}}}
            chunks = tool_call("generate_ui", {"id": "costs", "title": "Costs", "spec": spec}, f"g{time.time_ns()}")
        elif content == "count the files":
            chunks = [chunk({"content": "There are 3 files."}), chunk({}, "stop")]
        elif any(text_of(m).startswith("summarize ") for m in recent_users):
            asked = next(text_of(m) for m in recent_users if text_of(m).startswith("summarize "))
            chunks = [chunk({"content": f"Got {len(asked) - len('summarize ')} chars."}), chunk({}, "stop")]
        elif content == "mermaid":
            chunks = [chunk({"content": "A flow:\n\n```mermaid\ngraph LR\n  A[Start] --> B[End]\n```\n"}),
                      chunk({}, "stop")]
        elif any("what is it" in text_of(m) for m in recent_users):
            # A finished subagent's report can follow the question in the same request.
            asked = next(m for m in recent_users if "what is it" in text_of(m))
            parts = asked.get("content") if isinstance(asked.get("content"), list) else []
            type(self).image_reached_model = any(part.get("type") == "image_url" for part in parts)
            chunks = [chunk({"content": "Nice picture."}), chunk({}, "stop")]
        else:
            chunks = [chunk({"content": "Hi there."}), chunk({}, "stop")]
        body = ("".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def stream_slowly(self):
        """Two seconds of output, so the reader can scroll up while it arrives."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for index in range(20):
            self.wfile.write(f"data: {json.dumps(chunk({'content': f'line {index}' + chr(10) * 2}))}\n\n".encode())
            self.wfile.flush()
            time.sleep(0.1)
        self.wfile.write(f"data: {json.dumps(chunk({}, 'stop'))}\n\ndata: [DONE]\n\n".encode())
        self.wfile.flush()


def write_png(path):
    def block(kind, payload):
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + block(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
                     + block(b"IDAT", zlib.compress(b"\x00\xff\x00\x00")) + block(b"IEND", b""))


def mouse(code, x, y, release=False):
    return f"\x1b[<{code};{x + 1};{y + 1}{'m' if release else 'M'}".encode()


def wheel(up, x, y):
    return mouse(64 if up else 65, x, y)


class Terminal:
    def __init__(self, env, workspace, command=None):
        import pyte

        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLUMNS, 0, 0))
        command = command or [sys.executable, "-m", "coding_agent.tui", "--model", "local:web-test"]
        self.process = subprocess.Popen(command, stdin=slave, stdout=slave, stderr=slave, cwd=workspace, env=env,
                                        start_new_session=True)
        os.close(slave)
        self.screen = pyte.Screen(COLUMNS, ROWS)
        self.stream = pyte.ByteStream(self.screen)

    @property
    def lines(self):
        return self.screen.display

    def text(self):
        return "\n".join(self.lines)

    def pump(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            ready, _, _ = select.select([self.master], [], [], 0.02)
            if ready:
                try:
                    self.stream.feed(os.read(self.master, 65536))
                except OSError:
                    pass
            if self.process.poll() is not None:
                pytest.fail(f"client exited ({self.process.returncode}); screen:\n{self.text()}")

    def send(self, data, settle=0.5):
        os.write(self.master, data)
        self.pump(settle)

    def type(self, text):
        for character in text:
            os.write(self.master, character.encode())
            self.pump(0.02)
        self.pump(0.3)

    def wait_for(self, needle, timeout=25):
        end = time.monotonic() + timeout
        while needle not in self.text():
            if time.monotonic() > end:
                pytest.fail(f"no {needle!r} on screen:\n{self.text()}")
            self.pump(0.1)
        self.pump(0.3)

    def idle(self):
        return not any(word in self.lines[-1] for word in ("thinking", "streaming", "tool", "working", "waiting"))

    def ask(self, prompt, answer):
        """Send a prompt and wait for its turn to finish with `answer` on screen; allows any approval."""
        before = Model.calls
        self.type(prompt)
        self.send(ENTER, 0.3)
        end = time.monotonic() + 40
        while not (Model.calls > before and self.idle() and answer in self.text()):
            if time.monotonic() > end:
                pytest.fail(f"no {answer!r} after {prompt!r}:\n{self.text()}")
            if "Allow once" in self.text():
                self.send(ENTER, 0.5)
            self.pump(0.1)
        self.pump(0.4)

    def last(self, needle, whole_row=False):
        for y in range(len(self.lines) - 1, -1, -1):
            line = self.lines[y]
            if (line.strip() == needle) if whole_row else (needle in line):
                return line.index(needle), y
        pytest.fail(f"{needle!r} is not on screen:\n{self.text()}")

    def click(self, x, y, settle=1.2):
        self.send(mouse(0, x, y) + mouse(0, x, y, release=True), settle)

    def close(self):
        if self.process.poll() is None:
            os.write(self.master, b"\x11")
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        os.close(self.master)


@pytest.fixture
def terminal(tmp_path):
    pytest.importorskip("pyte")
    if client_command() is None:
        pytest.skip("no native client: run `npm ci` (and `npm run build`) in coding_agent/native-tui")
    Model.calls, Model.image_reached_model = 0, None
    model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    workspace = tmp_path / "demo"
    workspace.mkdir()
    (workspace / "hello.py").write_text("print('hello')\n")
    write_png(workspace / "shot.png")
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.json").write_text(json.dumps({"learning": {"enabled": False, "max_lessons": 200}}))
    env = {
        "PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "SYMPHONY_HOME": str(home),
        "TERM": "xterm-256color", "COLORTERM": "truecolor", "LANG": "C.UTF-8",
        "LOCAL_BASE_URL": f"http://127.0.0.1:{model.server_port}/v1", "LOCAL_MODEL": "web-test",
    }
    for key in ("SYMPHONY_TUI_BIN", "SCRIPTC_LIBNODE", "NO_PROXY"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    env["NO_PROXY"] = ",".join(filter(None, [env.get("NO_PROXY"), "127.0.0.1", "localhost"]))
    term = Terminal(env, workspace)
    try:
        term.wait_for("Ask Symphony", timeout=40)
        term.pump(1.0)
        yield term, workspace
    finally:
        term.close()
        model.shutdown()


def test_open_model_picker_updates_after_discovery(tmp_path, model, monkeypatch):
    pytest.importorskip("pyte")
    native = client_command()
    if native is None:
        pytest.skip("no native client: run npm ci and npm run build in coding_agent/native-tui")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr("core_ai.models.registry.model_catalog", ModelCatalog(list_models()))
    release = threading.Event()

    async def refresh(providers):
        assert "openai" in providers
        assert await asyncio.to_thread(release.wait, 30)
        register_model(ModelInfo(id="picker-refresh-test", provider="openai", api="responses"))
        return 1

    monkeypatch.setattr("coding_agent.web.server.refresh_models", refresh)
    server = Web(tmp_path, None, client="tui")
    term = None
    try:
        env = {
            "PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path),
            "TERM": "xterm-256color", "LANG": "C.UTF-8", "NO_PROXY": "127.0.0.1",
            "SYMPHONY_SERVER_URL": server.origin, "SYMPHONY_SERVER_TOKEN": server.token,
        }
        if os.environ.get("SCRIPTC_LIBNODE"):
            env["SCRIPTC_LIBNODE"] = os.environ["SCRIPTC_LIBNODE"]
        term = Terminal(env, tmp_path, command=native)
        term.wait_for("Ask Symphony", timeout=10)
        term.type("/model picker-refresh")
        term.wait_for("/model picker-refresh")
        assert "picker-refresh-test" not in term.text()
        release.set()
        term.wait_for("picker-refresh-test", timeout=10)
        term.send(ENTER)
        term.wait_for("Model switched to picker-refresh-test")
    finally:
        release.set()
        if term is not None:
            term.close()
        server.close()


def test_native_client_end_to_end(terminal):
    term, workspace = terminal

    # A long transcript scrolls quickly.
    for turn in range(25):
        term.ask(f"long {turn}", "A heading")
    latencies = []
    for _ in range(15):
        before = term.text()
        start = time.monotonic()
        os.write(term.master, wheel(up=True, x=40, y=10))
        while term.text() == before and time.monotonic() - start < 3:
            term.pump(0.003)
        latencies.append((time.monotonic() - start) * 1000)
        term.pump(0.08)
    latencies.sort()
    assert latencies[len(latencies) // 2] < 100, f"wheel latency {latencies}"

    # A reader scrolled up keeps their place while output streams below.
    term.send(b"\x1b[6~" * 40, 0.5)
    term.type("slow")
    term.send(ENTER, 0.6)
    for _ in range(5):
        term.send(wheel(up=True, x=40, y=10), 0.05)
    term.pump(0.3)
    top = term.lines[2:12]
    term.pump(3.0)
    assert term.lines[2:12] == top, "the transcript moved under a reader who scrolled up"
    term.send(b"\x1b[6~" * 40, 0.5)

    # Reasoning shows as a thought.
    term.ask("think", "Thought it through.")
    assert "Considering the request and the files" in term.text()

    # The details drawer opens from a row in the run's summary, and searches.
    term.ask("bash", "Ran it.")
    term.click(*term.last("for "), settle=0.8)
    term.click(*term.last("Bash"), settle=1.5)
    assert "DONE" in term.text() and "Esc" in term.text(), term.text()
    term.send(b"\t", 0.8)
    term.send(b"/", 0.6)
    term.type("there")
    term.send(ENTER, 1.0)
    assert "there" in term.text()
    term.send(ESC, 0.8)
    term.send(ESC, 0.5)

    # A subagent: its row, its screen, and the Ctrl+G list.
    term.ask("spawn", "Child done.")
    term.pump(1.0)
    x, y = term.last("Subagent counter", whole_row=True)
    term.click(x + 2, y, settle=1.5)
    text = term.text()
    assert "count the files" in text and "There are 3 files." in text and "Esc back" in text, text
    term.send(ESC, 0.8)
    term.send(b"\x07", 1.2)
    assert "Subagents · Enter inspect" in term.text() and "counter" in term.text(), term.text()
    term.send(ENTER, 1.2)
    assert "child " in term.text()
    term.send(ESC, 0.8)

    # A long paste waits in the composer as a marker that opens when clicked, and is sent in full.
    pasted = " ".join(["word"] * 60)
    term.type("summarize ")
    term.send(f"\x1b[200~{pasted}\x1b[201~".encode(), 0.6)
    x, y = term.last("[299 chars]")
    assert y >= ROWS - 8, "the marker should be in the composer"
    term.click(x + 2, y, settle=1.5)
    assert term.text().count("word word word") >= 3 and "[299 chars]" not in term.lines[y], term.text()
    term.send(ESC, 0.8)
    term.send(ENTER, 0.3)
    term.wait_for("Got 299 chars.", timeout=30)

    # A subagent's interface card draws on its own screen.
    term.ask("spawn painter", "Child shown.")
    term.pump(1.0)
    x, y = term.last("Subagent painter", whole_row=True)
    term.click(x + 2, y, settle=2.0)
    assert "Monthly cost" in term.text() and "$114/mo" in term.text(), term.text()
    term.send(ESC, 0.8)

    # An image pasted as its path becomes a marker that opens from the composer, reaches the model,
    # and opens from the transcript too.
    term.send(f"\x1b[200~{workspace / 'shot.png'}\x1b[201~".encode(), 0.6)
    x, y = term.last("[Image 1]")
    assert y >= ROWS - 8, "the marker should be in the composer"
    term.click(x + 2, y, settle=1.5)
    assert "shot.png" in term.text() and "1 × 1 px" in term.text(), term.text()
    term.send(ESC, 0.8)
    term.send(b"\x05", 0.3)  # the click left the cursor in the marker; Ctrl+E moves to the end
    term.type(" what is it")
    term.send(ENTER, 0.3)
    term.wait_for("Nice picture.", timeout=30)
    assert Model.image_reached_model is True
    x, y = term.last("[Image 1]")
    term.click(x + 2, y, settle=1.5)
    assert "shot.png" in term.text() and "1 × 1 px" in term.text(), term.text()
    term.send(ESC, 0.8)

    # Text selected with the mouse copies with Ctrl+Y.
    x, y = term.last("Nice picture.")
    term.send(mouse(0, x, y) + mouse(32, x + 6, y) + mouse(32, x + 12, y) + mouse(0, x + 12, y, release=True), 0.5)
    term.send(b"\x19", 0.8)
    assert "Copied 13 characters" in term.text(), term.text()

    # A Mermaid block is drawn as a diagram.
    term.ask("mermaid", "A flow:")
    term.pump(2.0)
    assert "Start" in term.text() and "End" in term.text() and "```" not in term.text(), term.text()

    # A modal scrolls with the wheel even with the pointer over the composer.
    term.type("/session")
    term.send(ENTER, 2.0)
    before = term.text()
    for _ in range(4):
        term.send(wheel(up=False, x=20, y=37), 0.15)
    assert term.text() != before, "the modal did not scroll"
    term.send(ESC, 0.8)
