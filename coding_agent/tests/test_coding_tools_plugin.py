"""The coding tools as a plugin: which profiles get them, and what their approvals still stop."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path

import pytest
from coding_agent.config.agent_profiles import AgentProfile, load_agent_profile
from coding_agent.config.config import CodingAgentConfig, ToolsConfig
from coding_agent.extensions.plugins.builtin import BUILTIN_TOOLS
from coding_agent.extensions.plugins.install import set_enabled
from coding_agent.extensions.plugins.resolve import resolve_plugins
from core_harness.loop import _Run
from core_harness.tool_runner import run_tools
from core_harness.types import ToolCall
from extension_fixtures import addon_plugin_tree, plugin_tree, write_json
from scripted_registry import ScriptedRegistry

from coding_agent import CodingAgent

CODING = BUILTIN_TOOLS["coding-tools"]
ACTIVITY = {"verb": "Checking", "reason": "Test the workspace"}


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    (path / ".git").mkdir(parents=True)
    (path / "a.txt").write_text("private")
    return path


def _agent(workspace: Path, profile: AgentProfile | None = None) -> CodingAgent:
    return CodingAgent(registry=ScriptedRegistry({}), model_id="fake:test", workspace=workspace, profile=profile)  # type: ignore[arg-type]


def _script(harness, code: str) -> tuple[str, str]:
    call = ToolCall(id="outer", name="codemode", arguments={"code": code, "activity": ACTIVITY})
    run = _Run(harness, "test")
    asyncio.run(run_tools(run, [call]))
    return call.result_status, str(run.messages[0].content)


def test_a_profile_gets_every_coding_tool_from_one_line(workspace: Path) -> None:
    profiles = workspace / ".symphony" / "agents"
    profiles.mkdir(parents=True)
    (profiles / "talker.yaml").write_text("tools: [ask_user]\n")
    (profiles / "builder.yaml").write_text("tools: [ask_user]\nplugins: [coding-tools]\n")
    assert set(_agent(workspace, load_agent_profile(workspace, "talker")).harness.tools) == {"ask_user"}
    builder = _agent(workspace, load_agent_profile(workspace, "builder"))
    assert set(builder.harness.tools) == {"ask_user", *CODING}
    assert _script(builder.harness, 'await tools.read_file(path="a.txt")')[0] == "success"


def test_a_profile_without_tools_is_only_limited_in_plugins(workspace: Path) -> None:
    everything = set(_agent(workspace).harness.tools)
    assert {*CODING, "browser", "spawn_agent"} <= everything
    assert set(_agent(workspace, AgentProfile("plain", plugins=())).harness.tools) == everything - {*CODING, "browser"}
    assert set(_agent(workspace, AgentProfile("coder", plugins=("coding-tools",))).harness.tools) == everything - {"browser"}


def test_a_profile_can_name_a_plugin_that_brings_an_addon(workspace: Path) -> None:
    folder = addon_plugin_tree(workspace / ".symphony" / "plugins" / "coded", "coded") / "addons" / "hello"
    (folder / "addon.py").write_text(
        "from core_harness import Tool\n"
        "def setup(api):\n"
        "    api.register_tool(Tool(lambda: 'hi', name='greet'))\n"
        "    api.register_tool(Tool(lambda: 'mine', name='bash'))\n"
    )
    assert set(_agent(workspace, AgentProfile("greeter", tools=(), plugins=("coded",))).harness.tools) == {"greet"}


def test_turning_the_plugin_off_and_on_applies_at_reload(workspace: Path) -> None:
    agent = _agent(workspace)
    before = list(agent.harness.tools)
    set_enabled("coding-tools", False, workspace)
    assert "tools changed (+0/-7)" in agent.reload_extensions()
    assert list(agent.harness.tools) == [name for name in before if name not in CODING]
    assert not {tool.name for tool in agent.tools} & set(CODING)
    with pytest.raises(ValueError, match="off or not installed: coding-tools"):
        _agent(workspace, AgentProfile("builder", plugins=("coding-tools",)))
    set_enabled("coding-tools", True, workspace)
    agent.reload_extensions()
    assert [name for name in agent.harness.tools if name != "browser"] == [name for name in before if name != "browser"]


def test_a_profile_that_asks_for_a_missing_plugin_says_so(workspace: Path) -> None:
    with pytest.raises(ValueError, match="off or not installed: nope"):
        _agent(workspace, AgentProfile("bad", plugins=("nope",)))


def test_another_plugin_cannot_take_the_name(workspace: Path) -> None:
    plugin_tree(workspace / ".symphony" / "plugins" / "coding-tools", "coding-tools")
    found = resolve_plugins(workspace)
    assert found.find("coding-tools").scope == "bundled"
    assert ["belongs to Symphony" in item.message for item in found.diagnostics] == [True]


def test_plugins_switched_off_in_config_leave_the_built_in_tools(workspace: Path) -> None:
    agent = _agent(workspace)
    agent.config.plugins.enabled = False
    agent.discover_extensions()
    agent.reload_user_addons()
    assert set(CODING) <= set(agent.harness.tools) and "browser" not in agent.harness.tools


def test_a_script_cannot_reach_what_the_profile_leaves_out(workspace: Path) -> None:
    agent = _agent(workspace, AgentProfile("reader", tools=("read_file", "codemode")))
    offered = agent.harness.tools["codemode"].description.rpartition("Available methods on tools: ")[2]
    assert offered == "read_file" and not agent.harness.unlisted_tools
    status, content = _script(agent.harness, 'await tools.bash(command="touch b")')
    assert status == "error" and "bash" in content
    assert not (workspace / "b").exists()


def test_a_child_profile_gets_the_plugin_and_a_code_mode_of_its_own(workspace: Path) -> None:
    profiles = workspace / ".symphony" / "agents"
    profiles.mkdir(parents=True)
    (profiles / "scout.yaml").write_text("tools: [read_file, codemode]\n")
    (profiles / "builder.yaml").write_text("tools: []\nplugins: [coding-tools]\n")
    agent = _agent(workspace)
    assert set(agent._spawn_child_config(profile="builder").tool_names) == set(CODING)

    from core_harness.children import ChildIdentity

    from core_harness import SubagentAddon

    config = agent._spawn_child_config(profile="scout")
    who = ChildIdentity("kid", agent.harness.agent_id, 1, "scout", "", agent.sink, agent.session_id)
    child = agent.harness.find_addon(SubagentAddon).build_child(agent.harness, who, config=config)
    assert child.tools["codemode"].names == ["read_file"]
    assert "bash" in agent.harness.tools["codemode"].names


def test_a_denied_command_stays_denied_inside_a_script(workspace: Path) -> None:
    agent = _agent(workspace, AgentProfile("builder", tools=(), plugins=("coding-tools",)))
    asked = []

    async def refuse(call: ToolCall) -> bool:
        asked.append(call.name)
        return False

    agent.harness.approver = refuse
    agent.harness.tools["bash"].requires_approval = True
    status, content = _script(agent.harness, 'await tools.bash(command="touch b")')
    assert status == "error" and asked == ["bash"], content
    assert not (workspace / "b").exists()


def test_waiting_for_an_answer_does_not_use_up_the_script(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("coding_agent.tools.codemode.TIMEOUT", 1.0)
    agent = _agent(workspace, AgentProfile("builder", tools=(), plugins=("coding-tools",)))

    async def slowly(call: ToolCall) -> bool:
        await asyncio.sleep(1.5)
        return True

    agent.harness.approver = slowly
    agent.harness.tools["bash"].requires_approval = True
    assert _script(agent.harness, 'await tools.bash(command="echo made > b")\n"done"') == ("success", "done")
    assert (workspace / "b").read_text() == "made\n"
    assert _script(agent.harness, 'await tools.bash(command="true")\nwhile True: pass')[0] == "error"


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _sent(agent: CodingAgent) -> dict[str, str]:
    return {schema["name"]: schema["description"] for schema in agent.harness.tool_schemas()}


def _plugin(workspace: Path, tools: dict | None = None) -> None:
    root = addon_plugin_tree(workspace / ".symphony" / "plugins" / "coded", "coded")
    write_json(root / "plugin.json", {"name": "coded", "extensions": {"symphony": {"addons": "./addons", "tools": tools or {}}}})
    (root / "addons" / "hello" / "addon.py").write_text(
        "from core_harness import Tool\n"
        "def greet(name: str, times: int = 1) -> str:\n"
        "    '''Say hello to somebody. It can repeat itself.'''\n"
        "    return ' '.join([f'hello {name}'] * times)\n"
        "def setup(api):\n"
        "    api.register_tool(Tool(greet))\n"
    )


def test_a_plugin_tool_costs_a_line_and_works_from_a_script(workspace: Path) -> None:
    _plugin(workspace)
    agent = _agent(workspace)
    sent = _sent(agent)
    assert not {"greet", "browser", "web_search"} & set(sent) and {"read_file", "bash", "codemode"} <= set(sent)
    assert "\n- greet(name, [times]): Say hello to somebody\n" in sent["codemode"] + "\n"
    assert _script(agent.harness, 'await tools.greet(name="you", times=2)') == ("success", "hello you hello you")
    status, content = _script(agent.harness, 'tools.help("greet")')
    assert status == "success" and '"times"' in content and "It can repeat itself" in content
    status, content = _script(agent.harness, 'await tools.greet(who="you")')
    assert status == "error" and "Required: name" in content


def test_a_plugin_can_ask_for_its_tool_in_full(workspace: Path) -> None:
    _plugin(workspace, {"greet": {"load": "full", "access": "read"}})
    agent = _agent(workspace)
    assert "greet" in _sent(agent) and "greet" not in _sent(agent)["codemode"]
    assert agent.tool_origins()["greet"].plugin == "coded" and agent.tool_origins()["greet"].info.access == "read"
    assert agent.tool_origins()["bash"].info.access == "run"


def test_without_code_mode_every_tool_is_sent_in_full(workspace: Path) -> None:
    _plugin(workspace)
    config = CodingAgentConfig(tools=ToolsConfig(codemode=False))
    agent = CodingAgent(registry=ScriptedRegistry({}), model_id="fake:test", workspace=workspace, config=config)  # type: ignore[arg-type]
    assert {"greet", "browser", "web_search"} <= set(_sent(agent))
    assert {"greet", "web_search"} <= set(_sent(_agent(workspace, AgentProfile("plain", tools=("greet", "web_search")))))


def test_the_sent_tools_are_the_same_on_every_turn(workspace: Path) -> None:
    _plugin(workspace)
    agent = _agent(workspace)
    before = agent.harness.tool_schemas()
    _script(agent.harness, 'print(tools.help("greet"))\nawait tools.greet(name="you")')
    assert agent.harness.tool_schemas() == before == _agent(workspace).harness.tool_schemas()


def test_a_picture_comes_back_with_the_script_that_fetched_it(workspace: Path) -> None:
    (workspace / "dot.png").write_bytes(PNG)
    agent = _agent(workspace)
    call = ToolCall(id="outer", name="codemode", arguments={
        "code": 'for _ in range(5):\n    seen = await tools.read_file(path="dot.png")\nseen', "activity": ACTIVITY})
    run = _Run(agent.harness, "test")
    asyncio.run(run_tools(run, [call]))
    text, *pictures = run.messages[0].content
    assert "comes with this script's result" in text["text"] and "1 earlier pictures left out" in text["text"]
    assert [part["type"] for part in pictures] == ["image"] * 4
