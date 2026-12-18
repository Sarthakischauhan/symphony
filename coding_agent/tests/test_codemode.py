from __future__ import annotations

import asyncio

import pytest
from coding_agent.addons.approvals import ApprovalAddon
from coding_agent.config.config import ApprovalConfig, ToolsConfig
from coding_agent.tools.toolset import build_tools
from core_ai.registry import ModelRegistry
from core_harness.loop import _Run
from core_harness.tool_runner import run_tools
from core_harness.types import HarnessLimitExceeded, ToolCall

from core_harness import CoreHarness, EventSink, HarnessConfig


def execute(path, code, maximum=None):
    sink = EventSink()
    approval = ApprovalAddon(path, sink, approvals=ApprovalConfig(deny=["*blocked*"]), unattended=True)
    harness = CoreHarness(
        registry=ModelRegistry(),
        model_id="test",
        system_prompt="",
        sink=sink,
        tools=build_tools(path),
        config=HarnessConfig(max_tool_calls=maximum),
        addons=[approval],
    )
    run = _Run(harness, "test")
    call = ToolCall(
        id="outer",
        name="codemode",
        arguments={
            "code": code,
            "activity": {"verb": "Checking", "reason": "Test the workspace"},
        },
    )
    asyncio.run(run_tools(run, [call]))
    assert len(run.messages) == 1
    assert run.messages[0].tool_call_id == "outer"
    return call.result_status, run.messages[0].content, run.tools_started


def test_opt_out(tmp_path):
    tools = build_tools(tmp_path, config=ToolsConfig(codemode=False))
    assert "codemode" not in {tool.name for tool in tools}


def test_parallel_reads_and_followup(tmp_path):
    (tmp_path / "a").write_text("first private")
    (tmp_path / "b").write_text("second private")
    assert execute(
        tmp_path,
        """import asyncio
files = await asyncio.gather(tools.read_file(path="a"), tools.read_file(path="b"))
print(sum("private" in s for s in files))
"first" in await tools.read_file(path="a")
""",
    ) == ("success", "2\ntrue", 4)


def test_denied_write(tmp_path):
    status, content, count = execute(tmp_path, 'await tools.write_file(path="blocked", content="oops")')
    assert status == "error" and "den" in content.lower(), content
    assert count == 2
    assert not (tmp_path / "blocked").exists()


def test_tool_limit(tmp_path):
    with pytest.raises(HarnessLimitExceeded):
        execute(tmp_path, 'await tools.read_file(path="a")', maximum=1)


@pytest.mark.parametrize(
    "script",
    [
        'open("/etc/passwd").read()',
        "import socket",
        "await mcp.list()",
        'await tools.mcp(action="list")',
        'await tools.codemode(code="1")',
        'await _call("codemode", {})',
        "import subprocess",
    ],
)
def test_disabled_access(tmp_path, script):
    status, _, count = execute(tmp_path, script)
    assert status == "error" and count == 1


def test_partial_output_and_validation(tmp_path):
    status, content, _ = execute(tmp_path, 'print("before")\nawait tools.read_file()')
    assert status == "error" and "before\nScript error:" in content and "path" in content, content


def test_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr("coding_agent.tools.codemode.TIMEOUT", 0.5)
    assert execute(tmp_path, "while True: pass") == ("error", "[tool:error] RuntimeError: Code Mode timed out", 1)


def test_oversized_batch_fails_before_dispatch(tmp_path):
    status, content, count = execute(
        tmp_path,
        """
import asyncio
await asyncio.gather(*[tools.read_file(path="a") for _ in range(65)])
""",
    )
    assert status == "error" and "call limit" in content
    assert count == 1


def test_handle_failure(tmp_path):
    (tmp_path / "a").write_text("ok")
    assert execute(
        tmp_path,
        """
try:
    await tools.read_file()
except RuntimeError:
    print("caught")
"ok" in await tools.read_file(path="a")
""",
    ) == ("success", "caught\ntrue", 3)


def test_unawaited_write_is_not_run(tmp_path):
    (tmp_path / "a").write_text("ok")
    status, _, count = execute(tmp_path, 'tools.write_file(path="b", content="oops")\nawait tools.read_file(path="a")')
    assert status == "success" and count == 2
    assert not (tmp_path / "b").exists()


def test_output_limit(tmp_path):
    status, content, _ = execute(tmp_path, 'print("x" * 128001)')
    assert status == "error" and "too large" in content


def test_write_order(tmp_path):
    assert execute(
        tmp_path,
        """import asyncio
await asyncio.gather(
    tools.write_file(path="a", content="first"),
    tools.write_file(path="a", content="last"),
)
"last" in await tools.read_file(path="a")
""",
    ) == ("success", "true", 4)


def test_batch_argument_limit(tmp_path):
    status, content, count = execute(tmp_path, 'await tools.write_file(path="a", content="x" * 1048576)')
    assert status == "error" and "1 MiB" in content
    assert count == 1 and not (tmp_path / "a").exists()
