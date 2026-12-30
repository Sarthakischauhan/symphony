"""A watched MCP event travels from a real HTTP server into a conversation, and again after a restart."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Callable

import pytest
from coding_agent.config.config import CodingAgentConfig, LearningConfig, McpConfig
from coding_agent.mcp_client.commands import run_mcp_command
from core_ai.registry import ModelRegistry

from coding_agent import CodingAgent

HARNESS_TESTS = str(Path(__file__).resolve().parent.parent / "core_harness" / "tests")


async def _until(condition: Callable[[], Any]) -> None:
    async with asyncio.timeout(15):
        while not condition():
            await asyncio.sleep(0.01)


def _agent(workspace: Path, url: str) -> CodingAgent:
    return CodingAgent(
        registry=ModelRegistry(), model_id="openai:o4-mini", workspace=workspace, session_id="s1",
        config=CodingAgentConfig(
            learning=LearningConfig(enabled=False), unattended=True,
            mcp=McpConfig.model_validate({"servers": {"tracker": {"url": url}}})))


async def _keys(host: CodingAgent) -> list[str]:
    return [item.key.rpartition(":")[2] for item in await host.harness.inbox.store.items("s1")]


@pytest.mark.e2e
@pytest.mark.parametrize("delivery", ["push", "poll"])
def test_a_conversation_catches_up_on_events_it_missed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delivery: str
) -> None:
    monkeypatch.syspath_prepend(HARNESS_TESTS)
    from mcp_events_fixture import EventServer, HttpFixture

    server = EventServer(delivery=(delivery,))

    def agent(url: str) -> CodingAgent:
        return _agent(tmp_path, url)

    keys = _keys

    async def scenario(url: str) -> None:
        first = agent(url)
        saved = first.persistence.session_dir("s1") / "subscriptions.json"
        cursor = lambda: json.loads(saved.read_text())["subscriptions"][0]["cursor"]  # noqa: E731
        first.start_mcp()
        await first.mcp.wait_settled(20)
        first.subscriptions.start()
        told = await run_mcp_command(
            first.mcp, "watch tracker issue.created repository=acme/harbor -- suggest labels",
            wait=10, subscriptions=first.subscriptions)
        assert "tracker" in told
        server.emit("e1")
        await _until(lambda: cursor() == "1")
        assert await keys(first) == ["e1"]
        await first.shutdown()
        await first.mcp.aclose()

        server.emit("e2")
        server.emit("elsewhere", repository="acme/other")
        server.emit("e3")
        second = agent(url)
        second.start_mcp()
        second.subscriptions.start()
        await _until(lambda: cursor() == "4")
        assert await keys(second) == ["e1", "e2", "e3"]
        await second.shutdown()
        await second.mcp.aclose()

    with HttpFixture(server) as http:
        asyncio.run(scenario(http.url))


@pytest.mark.e2e
def test_a_server_that_was_down_at_startup_is_followed_once_it_is_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(HARNESS_TESTS)
    from mcp_events_fixture import EventServer, HttpFixture

    server = EventServer()

    async def scenario(url: str, port: int) -> None:
        host = _agent(tmp_path, url)
        host.start_mcp()
        host.subscriptions.start()
        await run_mcp_command(host.mcp, "watch tracker issue.created repository=acme/harbor",
                              wait=0.1, subscriptions=host.subscriptions)
        await _until(lambda: host.mcp.get("tracker").status.state == "failed")
        await _until(lambda: host.subscriptions.rows()[0]["trouble"])
        with HttpFixture(server, port):
            await _until(lambda: host.subscriptions.rows()[0]["state"] == "listening")
            server.emit("e1")
            async with asyncio.timeout(15):
                while await _keys(host) != ["e1"]:
                    await asyncio.sleep(0.01)
            await host.shutdown()
            await host.mcp.aclose()

    with HttpFixture(EventServer()) as gone:
        url, port = gone.url, gone.port
    asyncio.run(scenario(url, port))
