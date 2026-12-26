from pathlib import Path

import pytest
from coding_agent.agent import CodingAgent
from coding_agent.config.agent_profiles import AgentProfile, load_agent_profile
from coding_agent.tools.mcp_tool import McpTool
from core_ai.registry import ModelRegistry

from core_harness import Tool


def test_profile_precedence_and_validation(tmp_path, monkeypatch):
    home = tmp_path / "home"
    workspace = tmp_path / "project"
    monkeypatch.setenv("SYMPHONY_HOME", str(home))
    (home / "agents").mkdir(parents=True)
    (home / "agents" / "reviewer.yml").write_text("model: user:model\n")
    project = workspace / ".symphony" / "agents"
    project.mkdir(parents=True)
    (project / "reviewer.yaml").write_text(
        "name: reviewer\nmodel: project:model\ninstructions: Review carefully.\ntools: [read_file, search]\n"
    )
    profile = load_agent_profile(workspace, "reviewer")
    assert profile == AgentProfile("reviewer", "project:model", "Review carefully.", ("read_file", "search"))
    with pytest.raises(ValueError, match="invalid agent profile name"):
        load_agent_profile(workspace, "../reviewer")
    (project / "reviewer.yaml").write_text("tools: bash\n")
    with pytest.raises(ValueError, match="tools must be"):
        load_agent_profile(workspace, "reviewer")
    (project / "reviewer.yaml").write_text("permission: full-access\n")
    with pytest.raises(ValueError, match="invalid agent profile fields"):
        load_agent_profile(workspace, "reviewer")


def test_profile_filters_tools_and_adds_instructions(tmp_path: Path):
    agent = CodingAgent(
        registry=ModelRegistry(), model_id="test:model", workspace=tmp_path,
        profile=AgentProfile("reviewer", instructions="Review carefully.", tools=("read_file", "search")),
    )
    assert set(agent.harness.tools) == {"read_file", "search"}
    assert "Review carefully." in agent.harness.system_prompt
    agent.reload_user_addons()
    assert set(agent.harness.tools) == {"read_file", "search"}
    agent.dispose_user_addons()


def test_child_profile_cannot_expand_parent_tools(tmp_path: Path):
    directory = tmp_path / ".symphony" / "agents"
    directory.mkdir(parents=True)
    (directory / "reviewer.yaml").write_text("instructions: Review carefully\ntools: [read_file]\n")
    agent = CodingAgent(registry=ModelRegistry(), model_id="test:model", workspace=tmp_path)
    config = agent._spawn_child_config(profile="reviewer")
    assert config.tool_names == ("read_file",)
    assert "Review carefully" in config.system_prompt
    (directory / "reviewer.yaml").write_text("tools: [not_available]\n")
    with pytest.raises(ValueError, match="unavailable tools"):
        agent._spawn_child_config(profile="reviewer")
    agent.dispose_user_addons()


def test_subscription_inherits_parent_or_uses_selected_model(tmp_path: Path):
    class Subscription:
        def _uses_codex_responses(self):
            return True

    registry = ModelRegistry()
    registry.register("openai", Subscription())
    agent = CodingAgent(registry=registry, model_id="openai:gpt-5.6-luna", workspace=tmp_path)
    assert agent._spawn_child_config().model_id is None
    assert agent._spawn_child_config(model_id="openai:gpt-5.6-luna").model_id == "openai:gpt-5.6-luna"
    directory = tmp_path / ".symphony" / "agents"
    directory.mkdir(parents=True)
    (directory / "reviewer.yaml").write_text("model: openai:gpt-5.6-sol\n")
    assert agent._spawn_child_config(profile="reviewer").model_id == "openai:gpt-5.6-sol"
    assert agent._spawn_child_config(profile="reviewer", model_id="openai:gpt-5.6-luna").model_id == "openai:gpt-5.6-luna"
    description = agent.harness.tools["spawn_agent"].description
    assert "openai:gpt-5.4-mini" in description
    assert "availability depends on your account" in description
    agent.dispose_user_addons()


def test_mcp_reload_registers_and_respects_profile(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("SYMPHONY_HOME", str(home))
    config = home / "config.json"
    config.parent.mkdir()
    config.write_text('{"mcp": {"servers": {}}}')
    agent = CodingAgent(registry=ModelRegistry(), model_id="test:model", workspace=tmp_path)
    assert "mcp" not in agent.harness.tools
    config.write_text('{"mcp": {"servers": {"local": {"command": "server"}}}}')

    async def scenario():
        assert "connecting local" in await agent.reload_mcp()

    import asyncio
    asyncio.run(scenario())
    assert "mcp" in agent.harness.tools
    assert "local" in agent.harness.tools["mcp"].description
    agent.dispose_user_addons()

    restricted = CodingAgent(
        registry=ModelRegistry(), model_id="test:model", workspace=tmp_path,
        profile=AgentProfile("reviewer", tools=("read_file",)),
    )

    async def restricted_reload():
        await restricted.reload_mcp()

    asyncio.run(restricted_reload())
    assert "mcp" not in restricted.harness.tools
    restricted.dispose_user_addons()

    explicit = CodingAgent(
        registry=ModelRegistry(), model_id="test:model", workspace=tmp_path, tools=[],
    )

    async def explicit_reload():
        await explicit.reload_mcp()

    asyncio.run(explicit_reload())
    assert "mcp" not in explicit.harness.tools
    explicit.dispose_user_addons()

    from coding_agent.mcp_client.manager import McpManager

    separate = McpManager(explicit.mcp.config, workspace=tmp_path)
    supplied = McpTool(tmp_path, manager=separate)
    restored = CodingAgent(
        registry=ModelRegistry(), model_id="test:model", workspace=tmp_path, tools=[supplied],
    )

    async def remove_and_restore():
        config.write_text('{"mcp": {"enabled": false, "servers": {"local": {"command": "server"}}}}')
        assert "disabled" in await restored.reload_mcp()
        assert "mcp" not in restored.harness.tools
        config.write_text('{"mcp": {"servers": {"local": {"command": "server"}}}}')
        await restored.reload_mcp()

    asyncio.run(remove_and_restore())
    assert restored.harness.tools["mcp"].manager is restored.mcp
    assert isinstance(restored.harness.tools["mcp"], McpTool)
    restored.dispose_user_addons()

    config.write_text('{"mcp": {"servers": {}}}')
    conflicted = CodingAgent(registry=ModelRegistry(), model_id="test:model", workspace=tmp_path)
    owned = Tool(lambda: "addon", name="mcp")
    conflicted.harness.tools["mcp"] = owned
    conflicted.tools.append(owned)
    config.write_text('{"mcp": {"servers": {"local": {"command": "server"}}}}')
    asyncio.run(conflicted.reload_mcp())
    assert isinstance(conflicted.harness.tools["mcp"], McpTool)
    conflicted.dispose_user_addons()

    gateway = McpTool(tmp_path, manager=explicit.mcp, config=explicit.mcp.config.model_copy(update={"max_output_chars": 10}))
    configured = CodingAgent(
        registry=ModelRegistry(), model_id="test:model", workspace=tmp_path, tools=[gateway],
    )
    config.write_text('{"mcp": {"max_output_chars": 50, "servers": {"local": {"command": "server"}}}}')

    async def limit_reload():
        await configured.reload_mcp()

    asyncio.run(limit_reload())
    assert configured.harness.tools["mcp"].config.max_output_chars == 50
    configured.dispose_user_addons()


def test_unknown_profile_tool_fails(tmp_path: Path):
    with pytest.raises(ValueError, match="unknown profile tools: missing"):
        CodingAgent(registry=ModelRegistry(), model_id="test:model", workspace=tmp_path,
                    profile=AgentProfile("bad", tools=("missing",)))
