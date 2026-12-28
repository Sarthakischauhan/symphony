from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from core_ai.types import StreamEvent

from core_harness import CoreHarness, HarnessConfig, McpAddon, MemoryPersistence, PersistenceAddon

_SERVERS = {"calc": {"command": sys.executable, "args": [str(Path(__file__).with_name("mcp_harness_fixture.py"))]}}


class Registry:
    def __init__(self, *calls: tuple[str, str]) -> None:
        self.calls = list(calls)
        self.offered: list[list[str]] = []

    async def stream(self, model_id, messages, tools):
        self.offered.append([tool["name"] for tool in tools])
        if len(self.offered) == 1:
            for index, (name, arguments) in enumerate(self.calls):
                yield StreamEvent(type="toolcall_start", content_index=index, tool_call_id=name, tool_name=name)
                yield StreamEvent(type="toolcall_delta", content_index=index, delta=arguments)
        else:
            yield StreamEvent(type="text_delta", delta="ok")
        yield StreamEvent(type="done")


def _results(result) -> list[str]:
    return [message.content for message in result.messages if message.role == "tool"]


def test_server_tools_are_offered_called_and_closed() -> None:
    registry = Registry(("mcp__calc__add", '{"a": 2, "b": 3}'), ("mcp__calc__explode", "{}"))

    async def run():
        async with CoreHarness(registry=registry, model_id="fake:m", system_prompt="s", config=HarnessConfig(),
                               mcp_servers=_SERVERS) as harness:
            result = await harness.run("go")
        return harness, result

    harness, result = asyncio.run(run())

    assert registry.offered == [["mcp__calc__add", "mcp__calc__explode"]] * 2
    assert _results(result)[0] == "5"
    assert _results(result)[1].startswith("[tool:error] McpToolError: calc/explode returned an error")
    assert harness.find_addon(McpAddon).manager.get("calc").status.state == "stopped"


def test_an_approval_gated_server_tool_resumes_in_a_new_harness() -> None:
    registry, store = Registry(("mcp__calc__add", '{"a": 1, "b": 1}')), MemoryPersistence()

    def harness() -> CoreHarness:
        addons = [PersistenceAddon(store), McpAddon(_SERVERS, requires_approval=lambda server, tool: True)]
        return CoreHarness(registry=registry, model_id="fake:m", system_prompt="s", config=HarnessConfig(),
                           addons=addons)

    async def run():
        async with harness() as first:
            paused = await first.run("go", session_id="s")
        async with harness() as second:
            return paused, await second.resume({"mcp__calc__add": True}, session_id="s")

    paused, result = asyncio.run(run())

    assert [call.name for call in paused.approvals] == ["mcp__calc__add"]
    assert _results(result) == ["2"]


def test_a_server_that_cannot_start_contributes_no_tools() -> None:
    registry = Registry()

    async def run():
        async with CoreHarness(registry=registry, model_id="fake:m", system_prompt="s", config=HarnessConfig(),
                               mcp_servers={"gone": {"command": "/nonexistent/server"}}) as harness:
            await harness.run("go")
            return harness.find_addon(McpAddon).manager.get("gone").status.state

    assert asyncio.run(run()) == "failed"
    assert registry.offered == [[]]


def test_logs_and_tokens_go_where_the_consumer_says(tmp_path: Path) -> None:
    async def run():
        async with CoreHarness(registry=Registry(), model_id="fake:m", system_prompt="s", config=HarnessConfig(),
                               mcp_servers=_SERVERS, mcp_state_dir=tmp_path) as harness:
            await harness.run("go")
            return harness.find_addon(McpAddon).manager.get("calc")

    connection = asyncio.run(run())

    assert connection.auth_root == tmp_path.resolve() / "auth"
    assert connection.stderr_path == tmp_path.resolve() / "logs" / "calc.log"
    assert connection.stderr_path.exists()


def test_an_approved_call_stays_paused_while_its_server_is_down() -> None:
    registry, store = Registry(("mcp__calc__add", '{"a": 1, "b": 1}')), MemoryPersistence()

    def harness(servers) -> CoreHarness:
        addons = [PersistenceAddon(store), McpAddon(servers, requires_approval=True)]
        return CoreHarness(registry=registry, model_id="fake:m", system_prompt="s", config=HarnessConfig(),
                           addons=addons)

    async def run():
        async with harness(_SERVERS) as first:
            await first.run("go", session_id="s")
        async with harness({"calc": {"command": "/nonexistent/server"}}) as down:
            with pytest.raises(ValueError, match="still paused"):
                await down.resume({"mcp__calc__add": True}, session_id="s")
        async with harness(_SERVERS) as back:
            return await back.resume({"mcp__calc__add": True}, session_id="s")

    assert _results(asyncio.run(run())) == ["2"]
