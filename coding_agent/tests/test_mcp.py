"""MCP client: config, the gateway tool, approvals, the CLI, and end to end runs.

Servers are real: ``mcp_fixture_server.py`` built on the official SDK, reached
over stdio, legacy SSE, streamable HTTP, and streamable HTTP behind the SDK's
OAuth authorization server. No test touches the network beyond 127.0.0.1.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx
import mcp_types as types
import pytest
from coding_agent.addons.approvals import ApprovalPolicy, matching_rule, rule_subjects
from coding_agent.agent import CodingAgent
from coding_agent.commands.cli_support import Context
from coding_agent.commands.mcp_cli import run as mcp_cli
from coding_agent.config.config import (
    ApprovalConfig,
    CodingAgentConfig,
    LearningConfig,
    McpConfig,
    McpServerConfig,
    ToolsConfig,
    load_coding_agent_config,
)
from coding_agent.mcp_client.auth import FileTokenStorage
from coding_agent.mcp_client.commands import run_mcp_command
from coding_agent.mcp_client.manager import McpConnection, McpManager, expand_env
from coding_agent.mcp_client.report import call_label, count_label, servers_report
from coding_agent.mcp_client.results import convert_result
from coding_agent.tools.mcp_tool import McpTool, McpToolError
from coding_agent.tools.toolset import build_tools
from mcp_servers import FIXTURE, serving, stdio_server
from scripted_registry import ScriptedRegistry

from core_harness import EventSink

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="


def manager(tmp_path: Path, servers: dict[str, dict], **kwargs: Any) -> McpManager:
    config = McpConfig.model_validate({"servers": servers, **kwargs.pop("config", {})})
    return McpManager(config, workspace=tmp_path, logs=tmp_path / "logs", auth_root=tmp_path / "auth", **kwargs)


# -- config -------------------------------------------------------------------


def test_server_transport_is_inferred_and_aliases_normalize() -> None:
    assert McpServerConfig(command="npx").transport == "stdio"
    assert McpServerConfig(url="https://x/mcp").transport == "http"
    assert McpServerConfig(url="https://x/sse", type="sse").transport == "sse"
    assert McpServerConfig.model_validate({"url": "https://x", "type": "streamable-http"}).transport == "http"


@pytest.mark.parametrize(
    "servers, message",
    [
        ({"bad name": {"command": "x"}}, "must be letters"),
        ({"ok": {"type": "stdio"}}, "needs a command"),
        ({"ok": {"type": "sse"}}, "needs a url"),
    ],
)
def test_invalid_servers_are_rejected(servers: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        McpConfig.model_validate({"servers": servers})


def test_claude_code_shaped_config_loads_from_settings(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"mcp": {"servers": {
        "files": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "."], "env": {"A": "1"}},
        "linear": {"type": "http", "url": "https://mcp.linear.app/mcp"},
        "legacy": {"type": "sse", "url": "https://example.com/sse", "headers": {"Authorization": "Bearer ${TOKEN}"}},
    }}}))
    config = load_coding_agent_config(path=path)
    assert {name: server.transport for name, server in config.mcp.servers.items()} == {
        "files": "stdio", "linear": "http", "legacy": "sse",
    }
    assert config.approvals.require_for_mcp is True


def test_expand_env_supports_defaults() -> None:
    env = {"TOKEN": "abc"}
    assert expand_env("Bearer ${TOKEN}", env) == "Bearer abc"
    assert expand_env("${MISSING:-fallback}/${MISSING}", env) == "fallback/"


def test_no_servers_means_no_mcp_tool(tmp_path: Path) -> None:
    empty = McpManager(McpConfig(), workspace=tmp_path)
    assert "mcp" not in {tool.name for tool in build_tools(tmp_path, mcp_manager=empty)}
    configured = manager(tmp_path, {"local": stdio_server()})
    tools = {tool.name: tool for tool in build_tools(tmp_path, mcp_manager=configured)}
    assert "Configured servers: local." in tools["mcp"].description
    disabled = manager(tmp_path, {"local": stdio_server()}, config={"enabled": False})
    assert "mcp" not in {tool.name for tool in build_tools(tmp_path, mcp_manager=disabled)}


def test_tool_schema_is_one_gateway_with_three_actions(tmp_path: Path) -> None:
    tool = McpTool(tmp_path, manager=manager(tmp_path, {"local": stdio_server()}))
    properties = tool.parameters["properties"]
    assert properties["action"]["enum"] == ["list", "describe", "call"]
    assert properties["arguments"]["type"] == "object"
    assert set(tool.parameters["required"]) == {"action", "activity"}
    with pytest.raises(ValueError, match="call needs both server and tool"):
        tool.validate_args(action="call", server="local")
    assert tool.prepare_args({"action": "call", "arguments": '{"a": 1}'})["arguments"] == {"a": 1}
    with pytest.raises(ValueError, match="JSON object"):
        tool.prepare_args({"action": "call", "arguments": "{nope"})


def test_the_sdk_loads_only_when_a_server_connects() -> None:
    import subprocess

    script = (
        "import sys\n"
        "import coding_agent.agent, coding_agent.tools.toolset, coding_agent.commands.mcp_cli\n"
        "print(any(name == 'mcp' or name.startswith(('mcp.', 'mcp_types')) for name in sys.modules))\n"
    )
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60, check=True)
    assert done.stdout.strip() == "False"


# -- results --------------------------------------------------------------------


def test_results_convert_text_images_resources_and_structured() -> None:
    result = types.CallToolResult(content=[
        types.TextContent(type="text", text="hello"),
        types.ImageContent(type="image", data=PNG, mime_type="image/png"),
        types.EmbeddedResource(type="resource", resource=types.TextResourceContents(uri="file:///a.txt", text="body")),
        types.ResourceLink(type="resource_link", name="doc", uri="https://x/doc", description="the doc"),
    ])
    content, is_error = convert_result(result, max_chars=1000)
    assert not is_error
    assert content[0] == {"type": "text", "text": "hello\n[resource file:///a.txt]\nbody\n[resource link doc: https://x/doc — the doc]"}
    assert content[1] == {"type": "image", "media_type": "image/png", "data": PNG}

    structured = types.CallToolResult(content=[], structured_content={"n": 5})
    assert convert_result(structured, max_chars=1000) == ('{\n  "n": 5\n}', False)
    long = types.CallToolResult(content=[types.TextContent(type="text", text="x" * 50)], is_error=True)
    text, is_error = convert_result(long, max_chars=10)
    assert is_error and text.startswith("xxxxxxxxxx\n… output truncated (50 chars")


# -- approvals ------------------------------------------------------------------


def test_only_calls_need_approval_and_rules_match_server_slash_tool(tmp_path: Path) -> None:
    policy = ApprovalPolicy(tmp_path)
    config = ApprovalConfig()
    call = {"action": "call", "server": "github", "tool": "create_issue", "arguments": {"title": "Bug"}}
    assert policy.prompt_for(config, "mcp", call) == 'Allow MCP tool call once?\ngithub/create_issue\n{"title": "Bug"}'
    assert policy.prompt_for(config, "mcp", {"action": "list"}) == ""
    assert policy.prompt_for(config, "mcp", {"action": "describe", "server": "github", "tool": "x"}) == ""
    assert rule_subjects("mcp", call, tmp_path) == {"mcp:github/create_issue"}
    assert matching_rule(["mcp:github/*"], "mcp", call, tmp_path) == "mcp:github/*"
    assert matching_rule(["mcp:linear/*"], "mcp", call, tmp_path) is None
    # A bash rule cannot allow an MCP call.
    assert matching_rule(["*"], "mcp", {"action": "list"}, tmp_path) is None
    allowed = ApprovalConfig(allow=["mcp:github/create_*"])
    assert policy.prompt_for(allowed, "mcp", call) == ""
    assert policy.prompt_for(ApprovalConfig(require_for_mcp=False), "mcp", call) == ""


# -- reports --------------------------------------------------------------------


def test_reports_label_calls_and_counts() -> None:
    assert call_label({"action": "call", "server": "gh", "tool": "x"}) == "gh › x"
    assert call_label({"action": "describe", "server": "gh", "tool": "x"}) == "describe gh/x"
    assert call_label({"action": "list"}) == "list"
    summaries = [
        {"name": "a", "state": "connected", "transport": "stdio", "tool_count": 2, "tools": [{"name": "t"}]},
        {"name": "b", "state": "needs_auth", "transport": "http", "error": "sign-in required"},
        {"name": "c", "state": "disabled", "transport": "stdio"},
    ]
    assert count_label(summaries) == "1/2 connected · 1 need sign-in"
    report = servers_report(summaries)
    assert "● a  stdio  connected · 2 tools" in report and "◐ b  http  needs sign-in · sign-in required" in report
    assert "No MCP servers configured" in servers_report([])


# -- live servers ---------------------------------------------------------------


@pytest.mark.slow
def test_stdio_server_lists_calls_and_follows_list_changes(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    changes: list[list[dict]] = []

    async def record(servers: list[dict]) -> None:
        changes.append(servers)

    async def scenario() -> None:
        mcp = manager(tmp_path, {"local": stdio_server()}, on_change=record)
        mcp.start()
        await mcp.wait_settled(30)
        status = mcp.get("local").status
        assert status.state == "connected", status.error
        assert (status.server_name, status.server_version) == ("fixture", "9.9.9")
        assert status.instructions == "Fixture server for Symphony tests."
        assert [t.name for t in status.tools] == ["echo", "add", "pixel", "explode", "noisy", "grow"]
        assert mcp.get("local").tool("add").read_only is True

        tool = McpTool(tmp_path, manager=mcp)
        assert await tool.run("call", server="local", tool="add", arguments={"a": 2, "b": 40}) == "42"
        assert await tool.run("call", server="local", tool="pixel") == [
            {"type": "image", "media_type": "image/png", "data": PNG}
        ]
        assert await tool.run("call", server="local", tool="noisy") == "quiet"
        with pytest.raises(McpToolError, match="local/explode returned an error"):
            await tool.run("call", server="local", tool="explode")
        with pytest.raises(McpToolError, match="has no tool 'nope'"):
            await tool.run("call", server="local", tool="nope")

        assert await tool.run("call", server="local", tool="grow") == "grown"
        for _ in range(50):
            if mcp.get("local").tool("extra"):
                break
            await asyncio.sleep(0.05)
        assert await tool.run("call", server="local", tool="extra", arguments={"x": "hi"}) == "HI"

        await mcp.aclose()
        assert mcp.get("local").status.state == "stopped"

    asyncio.run(scenario())
    states = [[server["state"] for server in change] for change in changes]
    assert states[0] == ["connecting"] and ["connected"] in states and states[-1] == ["stopped"]
    assert changes[-2][0]["tool_count"] == 7
    # Server stderr goes to its log file, never through to the terminal.
    assert "noisy wrote this" not in capfd.readouterr().err
    assert "noisy wrote this" in (tmp_path / "logs" / "local.log").read_text()


@pytest.mark.slow
def test_sse_and_streamable_http_servers(tmp_path: Path) -> None:
    async def scenario(sse: int, http: int) -> None:
        mcp = manager(tmp_path, {
            "legacy": {"type": "sse", "url": f"http://127.0.0.1:{sse}/sse"},
            "remote": {"url": f"http://127.0.0.1:{http}/mcp"},
        })
        mcp.start()
        await mcp.wait_settled(30)
        tool = McpTool(tmp_path, manager=mcp)
        for name, transport in (("legacy", "sse"), ("remote", "http")):
            status = mcp.get(name).status
            assert (status.state, status.transport) == ("connected", transport), status.error
            assert await tool.run("call", server=name, tool="echo", arguments={"text": name}) == f"echo: {name}"
        listing = await tool.run("list")
        assert "legacy (sse) — connected, 6 tools" in listing
        assert "remote (http) — connected, 6 tools" in listing
        assert "  - echo: Echo text back." in listing
        full = await tool.run("list", server="remote")
        assert "Second line of detail." in full and "add [read-only]" in full
        described = await tool.run("describe", server="remote", tool="echo")
        assert described.startswith("remote/echo\n\nEcho text back.")
        schema = json.loads(described.split("input schema:\n", 1)[1])
        assert schema["required"] == ["text"]
        await mcp.aclose()

    with serving("sse") as sse, serving("http") as http:
        asyncio.run(scenario(sse, http))


@pytest.mark.slow
def test_headers_expand_from_env_and_missing_auth_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FIXTURE_TOKEN", "s3cret")

    async def scenario(port: int) -> None:
        url = f"http://127.0.0.1:{port}/mcp"
        mcp = manager(tmp_path, {
            "good": {"url": url, "headers": {"Authorization": "Bearer ${FIXTURE_TOKEN}"}},
            "bad": {"url": url, "oauth": False},
            "no_oauth_offered": {"url": url},
        })
        mcp.start()
        await mcp.wait_settled(30)
        assert mcp.get("good").status.state == "connected"
        bad = mcp.get("bad").status
        assert bad.state == "failed"
        assert bad.error.startswith("HTTP 401 unauthorized · check the server's Authorization header")
        offered = mcp.get("no_oauth_offered").status
        assert offered.state == "failed" and "does not offer an OAuth sign-in" in offered.error
        with pytest.raises(McpToolError, match="'bad' is failed: HTTP 401"):
            await McpTool(tmp_path, manager=mcp).run("call", server="bad", tool="echo", arguments={"text": "x"})
        await mcp.aclose()

    with serving("http", "s3cret") as port:
        asyncio.run(scenario(port))


@pytest.mark.slow
def test_broken_servers_report_why(tmp_path: Path) -> None:
    async def scenario() -> None:
        mcp = manager(tmp_path, {
            "missing": {"command": "definitely-not-a-real-binary-xyz"},
            "crashes": {"command": sys.executable, "args": ["-c", "import sys; print('boom on start', file=sys.stderr); sys.exit(3)"]},
            "off": {**stdio_server(), "enabled": False},
            "refused": {"url": "http://127.0.0.1:9/mcp", "connect_timeout_seconds": 5},
        })
        mcp.start()
        await mcp.wait_settled(30)
        states = {s.name: s for s in mcp.statuses()}
        assert states["missing"].state == "failed" and "definitely-not-a-real-binary-xyz" in states["missing"].error
        assert states["crashes"].state == "failed" and "boom on start" in states["crashes"].error
        assert states["off"].state == "disabled"
        assert states["refused"].state == "failed"
        tool = McpTool(tmp_path, manager=mcp)
        with pytest.raises(McpToolError, match="is disabled"):
            await tool.run("describe", server="off", tool="echo")
        with pytest.raises(McpToolError, match="unknown MCP server 'nope'"):
            await tool.run("call", server="nope", tool="echo")
        listing = await tool.run("list")
        assert "missing (stdio) — failed:" in listing and "off (stdio) — disabled" in listing
        await mcp.aclose()

    asyncio.run(scenario())


@pytest.mark.slow
def test_tool_allowlist_and_reconnect(tmp_path: Path) -> None:
    async def scenario() -> None:
        mcp = manager(tmp_path, {"local": stdio_server(tools=["echo"])})
        mcp.start()
        await mcp.wait_settled(30)
        assert [t.name for t in mcp.get("local").status.tools] == ["echo"]
        first = mcp.get("local").session
        assert "local: connected · 1 tools" == await run_mcp_command(mcp, "reconnect local")
        assert mcp.get("local").session is not first
        assert await run_mcp_command(mcp, "reconnect nope") == "No MCP server named 'nope' (servers: local)."
        calls: list[str] = []

        async def reload() -> str:
            calls.append("reload")
            return "MCP configuration reloaded."

        assert await run_mcp_command(mcp, "reload", reload=reload) == "MCP configuration reloaded."
        assert calls == ["reload"]
        assert (await run_mcp_command(mcp, "reload extra", reload=reload)).startswith("Usage: /mcp")
        assert (await run_mcp_command(mcp, "bogus")).startswith("Usage: /mcp")
        assert "● local  stdio  connected · 1 tools" in await run_mcp_command(mcp, "")
        await mcp.aclose()

    asyncio.run(scenario())


def test_apply_adds_changes_and_removes_servers_without_restarting_unchanged(tmp_path: Path) -> None:
    async def scenario() -> None:
        mcp = manager(tmp_path, {
            "local": stdio_server(),
            "old": {"command": sys.executable, "args": ["-c", "import time; time.sleep(30)"]},
        })
        mcp.start()
        await mcp.wait_settled(30)
        original = mcp.get("local")
        assert original is not None and original.status.state == "connected"
        added = McpConfig.model_validate({"servers": {
            "local": stdio_server(),
            "renamed": {"command": sys.executable, "args": ["-c", "import time; time.sleep(30)"]},
        }}).servers
        names = await mcp.apply(mcp.config.model_copy(update={"servers": added}))
        assert names == ["renamed"]
        assert mcp.get("local") is original and original.status.state == "connected"
        assert mcp.get("old") is None and mcp.get("renamed") is not None
        await mcp.wait_settled(30)
        await mcp.aclose()

    asyncio.run(scenario())


def test_apply_disables_and_reenables_without_leaving_servers_stopped(tmp_path: Path) -> None:
    async def scenario() -> None:
        mcp = manager(tmp_path, {"local": stdio_server()})
        mcp.start()
        await mcp.wait_settled(30)
        disabled = mcp.config.model_copy(update={"enabled": False})
        assert await mcp.apply(disabled) == []
        assert mcp.get("local").status.state == "stopped"
        assert not mcp.started
        held = mcp.config.model_copy(update={
            "enabled": False,
            "servers": {**mcp.config.servers, "added": McpServerConfig.model_validate(stdio_server())},
        })
        assert await mcp.apply(held) == []
        assert mcp.get("added").status.state == "stopped"
        enabled = held.model_copy(update={"enabled": True})
        assert await mcp.apply(enabled) == ["local", "added"]
        await mcp.wait_settled(30)
        assert mcp.get("local").status.state == "connected"
        assert mcp.get("added").status.state == "connected"
        await mcp.aclose()

    asyncio.run(scenario())


def test_apply_releases_a_replaced_server_before_starting_it(tmp_path: Path) -> None:
    marker = tmp_path / "held"
    script = (
        "import pathlib, sys, time; "
        f"path = pathlib.Path({str(marker)!r}); "
        "path.touch(); "
        "time.sleep(30)"
    )
    replacement = "\n".join((
        "import pathlib, runpy, time",
        f"path = pathlib.Path({str(marker)!r})",
        "while path.exists():",
        "    time.sleep(0.01)",
        f"runpy.run_path({str(FIXTURE)!r}, run_name='__main__')",
    ))

    async def scenario() -> None:
        mcp = manager(tmp_path, {"local": {"command": sys.executable, "args": ["-c", script]}})
        mcp.start()
        for _ in range(100):
            if marker.exists():
                break
            await asyncio.sleep(0.05)
        assert marker.exists()
        changed = McpConfig.model_validate({"servers": {"local": {
            "command": sys.executable, "args": ["-c", replacement],
        }}})
        await mcp.apply(changed)
        marker.unlink()
        await mcp.wait_settled(30)
        assert mcp.get("local").status.state == "connected"
        await mcp.aclose()

    asyncio.run(scenario())


def test_overlapping_apply_waits_for_the_replaced_server(tmp_path: Path) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    original_stop = McpConnection.stop

    async def paused_stop(self: McpConnection) -> None:
        if self.name == "old":
            entered.set()
            await release.wait()
        await original_stop(self)

    async def scenario() -> None:
        mcp = manager(tmp_path, {
            "old": {"command": sys.executable, "args": ["-c", "import time; time.sleep(30)"]},
        })
        first = asyncio.create_task(mcp.apply(McpConfig.model_validate({"servers": {
            "old": {"command": sys.executable, "args": ["-c", "import time; time.sleep(31)"]},
        }})))
        await entered.wait()
        second = asyncio.create_task(mcp.apply(McpConfig.model_validate({"servers": {
            "old": {"command": sys.executable, "args": ["-c", "import time; time.sleep(32)"]},
        }})))
        await asyncio.sleep(0)
        assert mcp.get("old").config.args == ["-c", "import time; time.sleep(31)"]
        release.set()
        await first
        await second
        assert mcp.get("old").config.args == ["-c", "import time; time.sleep(32)"]
        await mcp.aclose()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(McpConnection, "stop", paused_stop)
        asyncio.run(scenario())


@pytest.mark.slow
def test_stopping_the_manager_ends_the_server_process(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    script = (
        "import os, sys, runpy; open(sys.argv[1], 'w').write(str(os.getpid())); "
        f"sys.argv = [{str(FIXTURE)!r}, 'stdio']; runpy.run_path({str(FIXTURE)!r}, run_name='__main__')"
    )

    async def scenario() -> None:
        mcp = manager(tmp_path, {"local": {"command": sys.executable, "args": ["-c", script, str(pid_file)]}})
        mcp.start()
        await mcp.wait_settled(30)
        assert mcp.get("local").status.state == "connected"
        await mcp.aclose()

    asyncio.run(scenario())
    pid = int(pid_file.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


# -- OAuth ----------------------------------------------------------------------


@pytest.mark.slow
def test_oauth_sign_in_end_to_end(tmp_path: Path) -> None:
    """Discovery, dynamic registration, PKCE and the browser redirect, for real."""
    from mcp_servers import free_port

    opened: list[str] = []

    async def browser(url: str) -> None:
        # Stands in for the user's browser: the fixture approves at once and
        # redirects to Symphony's local callback.
        opened.append(url)
        async with httpx.AsyncClient(follow_redirects=True) as client:
            response = await client.get(url)
        assert "Signed in." in response.text

    async def scenario(port: int) -> None:
        servers = {"secure": {"url": f"http://127.0.0.1:{port}/mcp"}}
        config = {"oauth_callback_port": free_port()}
        mcp = manager(tmp_path, servers, opener=browser, config=config)
        mcp.start()
        await mcp.wait_settled(30)
        # A background connect never opens a browser on its own.
        assert mcp.get("secure").status.state == "needs_auth" and opened == []

        status = await mcp.login("secure", timeout=30)
        assert status.state == "connected", status.error
        assert len(opened) == 1 and "code_challenge=" in opened[0]
        assert await McpTool(tmp_path, manager=mcp).run("call", server="secure", tool="echo", arguments={"text": "hi"}) == "echo: hi"
        await mcp.aclose()

        token_file = tmp_path / "auth" / "secure.json"
        assert token_file.stat().st_mode & 0o777 == 0o600
        saved = json.loads(token_file.read_text())
        assert saved["url"] == f"http://127.0.0.1:{port}/mcp" and saved["tokens"]["access_token"]

        # The next start reuses the saved token without a browser.
        again = manager(tmp_path, servers, opener=browser, config=config)
        again.start()
        await again.wait_settled(30)
        assert again.get("secure").status.state == "connected" and len(opened) == 1
        assert again.logout("secure") is True
        await again.aclose()
        assert not token_file.exists()

    with serving("oauth") as port:
        asyncio.run(scenario(port))


def test_token_storage_is_bound_to_the_url(tmp_path: Path) -> None:
    from mcp.shared.auth import OAuthToken

    async def scenario() -> None:
        storage = FileTokenStorage("s", "https://a/mcp", tmp_path)
        await storage.set_tokens(OAuthToken(access_token="t", token_type="Bearer"))
        assert (await storage.get_tokens()).access_token == "t"
        assert storage.has_tokens()
        assert await FileTokenStorage("s", "https://b/mcp", tmp_path).get_tokens() is None

    asyncio.run(scenario())


# -- CLI ------------------------------------------------------------------------


def test_cli_adds_lists_toggles_and_removes(tmp_path: Path) -> None:
    context = Context(tmp_path, tmp_path)
    added = mcp_cli(["add", "files", "--env", "ROOT=/tmp", "--", "npx", "-y", "server-filesystem", "."], context)
    assert added.ok and added.text == "Added MCP server files (stdio)."
    remote = mcp_cli(["add", "linear", "--url", "https://mcp.linear.app/mcp", "--header", "X-Team: core"], context)
    assert remote.text == "Added MCP server linear (http)."
    servers = load_coding_agent_config(tmp_path).mcp.servers
    assert servers["files"].command == "npx" and servers["files"].args == ["-y", "server-filesystem", "."]
    assert servers["files"].env == {"ROOT": "/tmp"}
    assert servers["linear"].headers == {"X-Team": "core"}

    assert mcp_cli(["disable", "linear"], context).text == "Disabled MCP server linear."
    assert load_coding_agent_config(tmp_path).mcp.servers["linear"].enabled is False
    assert mcp_cli(["enable", "linear"], context).text == "Enabled MCP server linear."
    assert mcp_cli(["remove", "files"], context).text == "Removed MCP server files."
    assert list(load_coding_agent_config(tmp_path).mcp.servers) == ["linear"]

    for argv, message in (
        (["add", "x"], "give --url URL"),
        (["add", "x", "--url", "https://a", "--", "cmd"], "not both"),
        (["remove", "ghost"], "no MCP server named 'ghost'"),
        (["login", "linear", "--timeout", "1"], None),
        (["add", "bad name", "--", "cmd"], "must be letters"),
    ):
        if message is None:
            continue
        outcome = mcp_cli(argv, context)
        assert not outcome.ok and message in outcome.text
    assert mcp_cli(["logout", "linear"], context).text == "No saved sign-in for linear."


@pytest.mark.slow
def test_cli_list_connects_and_reports(tmp_path: Path) -> None:
    context = Context(tmp_path, tmp_path)
    mcp_cli(["add", "local", "--", sys.executable, str(FIXTURE), "stdio"], context)
    outcome = mcp_cli(["list"], context)
    assert outcome.ok
    assert "MCP servers · 1/1 connected" in outcome.text
    assert "echo, add, pixel, explode, noisy, grow" in outcome.text


# -- the agent, end to end --------------------------------------------------------


@pytest.mark.slow
@pytest.mark.parametrize("codemode", [False, True], ids=["direct", "codemode"])
def test_agent_lists_describes_and_calls_through_an_approval(tmp_path: Path, codemode: bool) -> None:
    script = [
        [("mcp", {"action": "list"})],
        [("mcp", {"action": "describe", "server": "local", "tool": "add"})],
        [("mcp", {"action": "call", "server": "local", "tool": "add", "arguments": {"a": 20, "b": 22}})],
        [("mcp", {"action": "call", "server": "local", "tool": "echo", "arguments": {"text": "denied"}})],
    ]
    if codemode:
        code = """assert "add" in await mcp.list()
assert "input schema" in await mcp.describe("local", "add")
total = await mcp.call("local", "add", {"a": 20, "b": 22})
try:
    await mcp.call("local", "echo", {"text": "denied"})
except RuntimeError as exc:
    assert "denied by user" in str(exc)
int(total) + 1
"""
        script = [[("codemode", {"code": code})]]
    registry = ScriptedRegistry({"use the add tool": script})
    sink = EventSink()
    events: list[tuple[str, dict]] = []
    sink.subscribe(lambda event_type, payload: events.append((event_type, payload)))
    questions: list[dict] = []

    async def answer(**request: Any) -> str:
        questions.append(request)
        return "Allow once" if len(questions) == 1 else "Deny"

    sink.interaction.request_user_input = answer  # type: ignore[method-assign]
    config = CodingAgentConfig(
        learning=LearningConfig(enabled=False),
        tools=ToolsConfig(codemode=codemode),
        mcp=McpConfig.model_validate({"servers": {"local": stdio_server()}}),
    )
    agent = CodingAgent(registry=registry, model_id="fake:test-model", workspace=tmp_path, sink=sink, config=config)

    async def run() -> None:
        try:
            result = await agent.run("use the add tool")
            assert result.output_text == "all done"
        finally:
            await agent.shutdown()

    asyncio.run(run())

    completed = [p for e, p in events if e == "tool_execution_completed" and p.get("tool_name") == "mcp"]
    assert [p["status"] for p in completed] == ["success", "success", "success", "error"]
    results = [str(p.get("result")) for p in completed]
    assert results[0].startswith("local (stdio) — connected, 6 tools")
    assert results[1].startswith("local/add\n\nhints: read-only\n\nAdd two integers.")
    assert results[2] == "42"
    assert "denied by user" in results[3]

    assert [q["metadata"]["target"] for q in questions] == ["local/add", "local/echo"]
    assert questions[0]["question"] == 'Allow MCP tool call once?\nlocal/add\n{"a": 20, "b": 22}'
    # The model saw the result of the approved call.
    last_messages = registry.calls[-1]
    if codemode:
        assert [m.content for m in last_messages if m.role == "tool"] == ["43"]
    else:
        assert any(m.role == "tool" and "42" == m.content for m in last_messages)

    statuses = [p["servers"] for e, p in events if e == "mcp_status"]
    assert statuses and statuses[0][0]["state"] == "connecting"
    assert any(s[0]["state"] == "connected" and s[0]["tool_count"] == 6 for s in statuses)
    assert statuses[-1][0]["state"] == "stopped"
