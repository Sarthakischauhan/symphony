from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from coding_agent.agent import CodingAgent
from coding_agent.config.agent_profiles import AgentProfile
from coding_agent.config.config import CodingAgentConfig, LearningConfig, ToolsConfig
from coding_agent.config.prompts import CODEMODE_GUIDANCE
from coding_agent.protocols import commands
from coding_agent.tui.commands import CommandManager
from scripted_registry import ScriptedRegistry


@pytest.mark.parametrize("enabled,restricted", [(True, False), (False, False), (True, True)])
def test_discovery_matches_available_tools(tmp_path, enabled, restricted):
    async def run():
        registry = ScriptedRegistry({})
        agent = CodingAgent(
            registry=registry, workspace=tmp_path, model_id="fake:test-model",
            config=CodingAgentConfig(tools=ToolsConfig(codemode=enabled), learning=LearningConfig(enabled=False)),
            profile=AgentProfile("reader", tools=("read_file",)) if restricted else None,
        )
        try:
            available = enabled and not restricted
            assert commands.slash_command(agent, "/codemode") == "/codemode"
            report = await commands.execute(agent, "/codemode")
            notices = []
            await CommandManager(SimpleNamespace(_agent=agent, add_notice=notices.append)).run("/codemode")
            assert notices == [report]
            assert not registry.calls
            assert ("Enabled" in report) == available
            if available:
                assert "Try asking" in report and "read_file" in report and "MCP:" not in report
                profiles = tmp_path / ".symphony" / "agents"
                profiles.mkdir(parents=True, exist_ok=True)
                (profiles / "reader.yaml").write_text("tools: [read_file]")
                assert CODEMODE_GUIDANCE not in agent._spawn_child_config(profile="reader").system_prompt
            else:
                assert ("Unavailable" if restricted else "Disabled") in report
            agent.apply_system_prompt()
            assert agent.harness.system_prompt.count(CODEMODE_GUIDANCE) == int(available)
            assert (CODEMODE_GUIDANCE in agent._spawn_child_config().system_prompt) == available
            await agent.run("Compare the files")
            assert (CODEMODE_GUIDANCE in registry.calls[0][0].content) == available
        finally:
            await agent.shutdown()

    asyncio.run(run())
