"""Fixtures for the Symphony Web tests: a stub OpenAI-compatible model, the built UI, and a running Web."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from coding_agent.web.assets import resolve_static
from web_harness import Web


@pytest.fixture
def model(monkeypatch):
    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = json.dumps({"data": [{"id": "web-test"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages = data["messages"]
            prompt = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
            title_request = bool(
                messages and messages[0]["role"] == "system"
                and "Name this coding-agent conversation" in str(messages[0]["content"])
            )
            if not title_request and "slow" in str(prompt):
                time.sleep(1)
            if title_request:
                delta, reason = {"content": "Write a file"}, "stop"
            elif "delegate" in str(prompt) and messages[-1]["role"] != "tool":
                delta = {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "spawn-1",
                            "type": "function",
                            "function": {
                                "name": "spawn_agent",
                                "arguments": json.dumps(
                                    {"prompt": "child slow task", "label": "Helper", "background": True}
                                ),
                            },
                        }
                    ]
                }
                reason = "tool_calls"
            elif "write" in str(prompt).lower() and messages[-1]["role"] != "tool":
                delta = {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "write-1",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps(
                                    {
                                        "path": ".symphony/artifacts/table/table.csv" if "csv" in str(prompt) else "web-result.txt",
                                        "content": "a,b\n1,2\n" if "csv" in str(prompt) else "Web works\n",
                                        "activity": {"verb": "Writing", "reason": "Create the requested file."},
                                    }
                                ),
                            },
                        }
                    ]
                }
                if "csv" in str(prompt):
                    delta["tool_calls"].append({
                        "index": 1, "id": "present-1", "type": "function",
                        "function": {"name": "create_artifact", "arguments": json.dumps({
                            "path": ".symphony/artifacts/table/table.csv", "kind": "csv",
                            "activity": {"verb": "Presenting", "reason": "Show table."},
                        })},
                    })
                reason = "tool_calls"
            else:
                delta, reason = {"content": "Web task completed"}, "stop"
            chunks = [
                {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]},
            ]
            body = ("".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("LOCAL_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setenv("LOCAL_MODEL", "web-test")
    yield
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="session")
def static():
    return resolve_static()


@pytest.fixture
def web(tmp_path, model, static):
    server = Web(tmp_path, static)
    yield server
    server.close()
