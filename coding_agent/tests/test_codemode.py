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
        registry=ModelRegistry(), model_id="test", system_prompt="", sink=sink,
        tools=build_tools(path, config=ToolsConfig(codemode=True)),
        config=HarnessConfig(max_tool_calls=maximum), addons=[approval],
    )
    run = _Run(harness, "test")
    call = ToolCall(id="outer", name="codemode", arguments={
        "code": code, "activity": {"verb": "Checking", "reason": "Test the workspace"},
    })
    asyncio.run(run_tools(run, [call]))
    assert len(run.messages) == 1
    assert run.messages[0].tool_call_id == "outer"
    return call.result_status, run.messages[0].content, run.tools_started


def test_opt_in(tmp_path):
    assert "codemode" not in {tool.name for tool in build_tools(tmp_path)}


def test_parallel_reads_and_followup(tmp_path):
    (tmp_path / "a").write_text("first private")
    (tmp_path / "b").write_text("second private")
    assert execute(tmp_path, """
        const files = await Promise.all(["a","b"].map(path => tools.read_file({path})));
        text(files.map(s => s.includes("private")));
        return (await tools.read_file({path:"a"})).includes("first");
    """) == ("success", "[true,true]\ntrue", 4)


def test_denied_write(tmp_path):
    status, content, count = execute(tmp_path, 'await tools.write_file({path:"blocked",content:"oops"})')
    assert status == "error" and "den" in content.lower(), content
    assert count == 2
    assert not (tmp_path / "blocked").exists()


def test_tool_limit(tmp_path):
    with pytest.raises(HarnessLimitExceeded):
        execute(tmp_path, 'await tools.read_file({path:"a"})', maximum=1)


def test_globals(tmp_path):
    assert execute(tmp_path, """
        return [typeof process, typeof require, typeof fetch, typeof tools.codemode];
    """) == ("success", '["undefined","undefined","undefined","undefined"]', 1)


def test_partial_output_and_validation(tmp_path):
    status, content, _ = execute(tmp_path, 'text("before"); await tools.read_file({})')
    assert status == "error" and "before\nScript error:" in content and "path" in content, content


def test_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr("coding_agent.tools.codemode.TIMEOUT", 0.5)
    assert execute(tmp_path, "while (true) {}") == ("error", "[tool:error] RuntimeError: Code Mode timed out", 1)


def test_oversized_batch_fails_before_dispatch(tmp_path):
    status, content, count = execute(tmp_path, """
        await Promise.all(Array.from({length:65}, () => tools.read_file({path:"a"})));
    """)
    assert status == "error" and "call limit" in content
    assert count == 1


def test_all_settled_handles_one_failure(tmp_path):
    (tmp_path / "a").write_text("ok")
    assert execute(tmp_path, """
        const replies = await Promise.allSettled([tools.read_file({path:"a"}), tools.read_file({})]);
        return replies.map(r => r.status);
    """) == ("success", '["fulfilled","rejected"]', 3)
