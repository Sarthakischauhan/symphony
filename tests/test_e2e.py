from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import pytest
from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.agent import CodingAgent
from coding_agent.config.config import CodingAgentConfig, LearningConfig, McpConfig, ToolsConfig
from core_ai.providers.openai import OpenAIProvider
from core_ai.registry import ModelRegistry
from fastapi.testclient import TestClient

from core_harness import EventSink, NullPersistence, Tool
from core_server import ServerConfig, SupportedModel, create_app

ROOT = Path(__file__).resolve().parent.parent
MCP_FIXTURE = ROOT / "coding_agent" / "tests" / "mcp_fixture_server.py"
E2E_MODEL_NAME = "o4-mini"
E2E_MODEL_ID = f"openai:{E2E_MODEL_NAME}"


@dataclass
class ScriptedHttpResponse:
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    sse_chunks: list[dict[str, Any]] = field(default_factory=list)
    json_body: dict[str, Any] | None = None


def _sse_text(text: str, *, prompt_tokens: int = 12, completion_tokens: int = 6) -> ScriptedHttpResponse:
    mid = max(1, len(text) // 2)
    parts = [text[:mid], text[mid:]] if len(text) > 1 else [text]
    chunks: list[dict[str, Any]] = [
        {
            "id": "chatcmpl-e2e",
            "object": "chat.completion.chunk",
            "model": E2E_MODEL_NAME,
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": part}, "finish_reason": None}],
        }
        for part in parts
        if part
    ]
    chunks.append(
        {
            "id": "chatcmpl-e2e",
            "object": "chat.completion.chunk",
            "model": E2E_MODEL_NAME,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        }
    )
    return ScriptedHttpResponse(sse_chunks=chunks)


def _sse_tool_call(
    call_id: str,
    name: str,
    arguments: dict[str, Any],
    *,
    prompt_tokens: int = 10,
    completion_tokens: int = 8,
) -> ScriptedHttpResponse:
    encoded = json.dumps(arguments)
    split = max(1, len(encoded) // 2)
    return ScriptedHttpResponse(
        sse_chunks=[
            {
                "id": "chatcmpl-e2e",
                "object": "chat.completion.chunk",
                "model": E2E_MODEL_NAME,
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": call_id,
                                    "type": "function",
                                    "function": {"name": name, "arguments": encoded[:split]},
                                }
                            ],
                        },
                        "finish_reason": None,
                    }
                ],
            },
            {
                "id": "chatcmpl-e2e",
                "object": "chat.completion.chunk",
                "model": E2E_MODEL_NAME,
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {"index": 0, "function": {"arguments": encoded[split:]}}
                            ]
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                },
            },
        ]
    )


class LocalOpenAIServer:
    def __init__(self, responder: Callable[[dict[str, Any], int], ScriptedHttpResponse]) -> None:
        self.responder = responder
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8") if length else "{}"
                payload = json.loads(raw)
                with outer._lock:
                    index = len(outer.requests)
                    outer.requests.append(payload)
                reply = outer.responder(payload, index)
                self.send_response(reply.status)
                if reply.status != 200:
                    body = json.dumps(reply.json_body or {"error": {"message": f"HTTP {reply.status}"}}).encode("utf-8")
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    for key, value in reply.headers.items():
                        self.send_header(key, value)
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                for key, value in reply.headers.items():
                    self.send_header(key, value)
                self.end_headers()
                for chunk in reply.sse_chunks:
                    line = f"data: {json.dumps(chunk)}\n\n".encode("utf-8")
                    self.wfile.write(line)
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

            def log_message(self, format: str, *args: Any) -> None:
                del format, args

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}/v1"

    def __enter__(self) -> LocalOpenAIServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


def _registry_for(server: LocalOpenAIServer) -> ModelRegistry:
    registry = ModelRegistry()
    registry.register("openai", OpenAIProvider(api_key="e2e-test-key", base_url=server.base_url))
    return registry


def _e2e_config(*, mcp: McpConfig | None = None) -> CodingAgentConfig:
    return CodingAgentConfig(
        tools=ToolsConfig(codemode=False),
        learning=LearningConfig(enabled=False),
        mcp=mcp or McpConfig(),
    )


@pytest.mark.e2e
def test_e2e_agent_http_sse_multistep_tool_loop(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    script = [
        _sse_tool_call(
            "call-write",
            "write_file",
            {
                "path": "hello.txt",
                "content": "alpha\nbeta\n",
                "activity": {"verb": "Creating", "reason": "seed hello.txt"},
            },
        ),
        _sse_tool_call(
            "call-read",
            "read_file",
            {
                "path": "hello.txt",
                "activity": {"verb": "Reading", "reason": "verify hello.txt"},
            },
        ),
        _sse_tool_call(
            "call-bash",
            "bash",
            {
                "command": "wc -l < hello.txt",
                "activity": {"verb": "Checking", "reason": "count lines"},
            },
        ),
        _sse_text("Created hello.txt with 2 lines."),
    ]

    with LocalOpenAIServer(lambda _payload, idx: script[idx]) as server:
        events: list[str] = []

        class RecordingSink(EventSink):
            async def emit(self, event_type: Any, payload: Any = None) -> None:
                del payload
                events.append(str(event_type))

        sink = RecordingSink()
        persistence = JsonlPersistence(tmp_path / "sessions")
        registry = _registry_for(server)
        agent = CodingAgent(
            registry=registry,
            model_id=E2E_MODEL_ID,
            workspace=workspace,
            persistence=persistence,
            sink=sink,
            config=_e2e_config(),
        )
        result = asyncio.run(agent.run("Create hello.txt and count its lines"))

    assert result.output_text == "Created hello.txt with 2 lines."
    assert (workspace / "hello.txt").read_text(encoding="utf-8") == "alpha\nbeta\n"
    assert len(server.requests) == 4
    assert [call.name for call in result.tool_calls] == ["write_file", "read_file", "bash"]
    assert result.usage.total_tokens > 0
    assert "run_started" in events
    assert "tool_execution_started" in events
    assert "tool_execution_completed" in events
    assert "text_delta" in events
    assert "run_completed" in events
    final_messages = server.requests[-1]["messages"]
    tool_outputs = [m["content"] for m in final_messages if m.get("role") == "tool"]
    assert any("alpha" in out and "beta" in out for out in tool_outputs)
    assert any("2" in out for out in tool_outputs)


@pytest.mark.e2e
def test_e2e_tool_error_recovery_over_http(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    script = [
        _sse_tool_call(
            "call-missing",
            "read_file",
            {
                "path": "does-not-exist.txt",
                "activity": {"verb": "Reading", "reason": "check missing file"},
            },
        ),
        _sse_text("File does-not-exist.txt is missing."),
    ]

    with LocalOpenAIServer(lambda _payload, idx: script[idx]) as server:
        agent = CodingAgent(
            registry=_registry_for(server),
            model_id=E2E_MODEL_ID,
            workspace=workspace,
            persistence=JsonlPersistence(tmp_path / "sessions"),
            config=_e2e_config(),
        )
        result = asyncio.run(agent.run("Read does-not-exist.txt"))

    assert result.output_text == "File does-not-exist.txt is missing."
    assert len(server.requests) == 2
    tool_messages = [m["content"] for m in server.requests[1]["messages"] if m.get("role") == "tool"]
    assert len(tool_messages) == 1 and "error: file not found" in tool_messages[0]


@pytest.mark.e2e
def test_e2e_transient_http_429_and_500_retry_recovery(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    script = [
        ScriptedHttpResponse(status=429, headers={"Retry-After": "0"}, json_body={"error": {"message": "rate limited"}}),
        ScriptedHttpResponse(status=500, json_body={"error": {"message": "server hiccup"}}),
        _sse_text("Recovered after transient errors."),
    ]

    with LocalOpenAIServer(lambda _payload, idx: script[idx]) as server:
        agent = CodingAgent(
            registry=_registry_for(server),
            model_id=E2E_MODEL_ID,
            workspace=workspace,
            persistence=JsonlPersistence(tmp_path / "sessions"),
            config=_e2e_config(),
        )
        result = asyncio.run(agent.run("Say hello"))

    assert result.output_text == "Recovered after transient errors."
    assert len(server.requests) == 3


@pytest.mark.e2e
def test_e2e_session_persistence_and_resume(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    sessions = tmp_path / "sessions"
    script = [
        _sse_text("Remembered token: COBALT-42."),
        _sse_text("The token was COBALT-42."),
    ]

    with LocalOpenAIServer(lambda _payload, idx: script[idx]) as server:
        first = CodingAgent(
            registry=_registry_for(server),
            model_id=E2E_MODEL_ID,
            workspace=workspace,
            persistence=JsonlPersistence(sessions),
            config=_e2e_config(),
        )
        r1 = asyncio.run(first.run("Remember COBALT-42"))
        session_id = first.session_id

        resumed = CodingAgent(
            registry=_registry_for(server),
            model_id=E2E_MODEL_ID,
            workspace=workspace,
            persistence=JsonlPersistence(sessions),
            session_id=session_id,
            config=_e2e_config(),
        )
        r2 = asyncio.run(resumed.run("What was the token?"))

    assert r1.output_text == "Remembered token: COBALT-42."
    assert r2.output_text == "The token was COBALT-42."
    assert len(server.requests) == 2
    second_turn_messages = server.requests[1]["messages"]
    joined = "\n".join(str(m.get("content", "")) for m in second_turn_messages)
    assert "Remember COBALT-42" in joined
    assert "Remembered token: COBALT-42." in joined


@pytest.mark.e2e
def test_e2e_core_server_http_sse_run_lifecycle() -> None:
    script = [
        _sse_tool_call("call-echo", "echo", {"text": "symphony-e2e"}),
        _sse_text("Echoed symphony-e2e."),
    ]

    def echo(text: str) -> str:
        return f"echo:{text}"

    with LocalOpenAIServer(lambda _payload, idx: script[idx]) as server:
        config = ServerConfig(
            registry=_registry_for(server),
            model_id=E2E_MODEL_ID,
            supported_models=[SupportedModel(slug=E2E_MODEL_ID, label="E2E OpenAI")],
            tools=[Tool(echo)],
            persistence=NullPersistence(),
        )
        app = create_app(config)
        with TestClient(app) as client:
            health = client.get("/health")
            assert health.status_code == 200
            models = client.get("/models")
            assert models.status_code == 200
            providers = models.json()["providers"]
            assert any(m["id"] == E2E_MODEL_ID for p in providers for m in p["models"])
            accepted = client.post("/runs", json={"message": "Echo symphony-e2e"})
            assert accepted.status_code == 202
            body = accepted.json()
            stream_resp = client.get(body["events_url"])
            assert stream_resp.status_code == 200
            sse_events = [
                line.removeprefix("event: ").strip()
                for line in stream_resp.text.splitlines()
                if line.startswith("event: ")
            ]
            status_resp = client.get(f"/runs/{body['run_id']}")
            assert status_resp.status_code == 200
            assert status_resp.json()["status"] == "completed"

    assert "run_started" in sse_events
    assert "tool_execution_started" in sse_events
    assert "tool_execution_completed" in sse_events
    assert "text_delta" in sse_events
    assert "run_completed" in sse_events
    assert "Echoed symphony-e2e." in stream_resp.text


@pytest.mark.e2e
def test_e2e_cli_entrypoints_and_cold_import_isolation() -> None:
    symphony_ver = subprocess.run(
        [sys.executable, "-m", "coding_agent.cli", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert symphony_ver.returncode == 0, symphony_ver.stderr
    assert symphony_ver.stdout.strip().startswith("symphony ")

    server_ver = subprocess.run(
        [sys.executable, "-m", "core_server", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert server_ver.returncode == 0, server_ver.stderr
    assert server_ver.stdout.strip().startswith("core-server ")

    isolation = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, coding_agent.cli; assert 'textual' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert isolation.returncode == 0, isolation.stderr


@pytest.mark.e2e
def test_e2e_mcp_tool_roundtrip_inside_agent(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    mcp_config = McpConfig.model_validate(
        {
            "servers": {
                "fixture": {
                    "command": sys.executable,
                    "args": [str(MCP_FIXTURE), "stdio"],
                }
            }
        }
    )
    script = [
        _sse_tool_call(
            "call-mcp",
            "mcp",
            {
                "action": "call",
                "server": "fixture",
                "tool": "add",
                "arguments": {"a": 19, "b": 23},
                "activity": {"verb": "Calling", "reason": "test MCP fixture add"},
            },
        ),
        _sse_text("MCP returned 42."),
    ]

    async def run_with_mcp() -> tuple[str, list[dict[str, Any]]]:
        with LocalOpenAIServer(lambda _payload, idx: script[idx]) as server:
            agent = CodingAgent(
                registry=_registry_for(server),
                model_id=E2E_MODEL_ID,
                workspace=workspace,
                persistence=JsonlPersistence(tmp_path / "sessions"),
                config=_e2e_config(mcp=mcp_config),
            )
            agent.mcp.start()
            await agent.mcp.wait_settled(15)
            try:
                result = await agent.run("Call fixture add via MCP")
                return result.output_text, server.requests
            finally:
                await agent.mcp.aclose()

    output_text, requests = asyncio.run(run_with_mcp())
    assert output_text == "MCP returned 42."
    assert len(requests) == 2
    tool_outputs = [m["content"] for m in requests[1]["messages"] if m.get("role") == "tool"]
    assert any("42" in out for out in tool_outputs)
