"""Product system prompts stay distinct for parent vs child."""

from __future__ import annotations

from pathlib import Path

from coding_agent.agent import CodingAgent
from coding_agent.config.config import CodingAgentConfig, LearningConfig, default_coding_agent_harness
from coding_agent.config.personalities import PERSONALITY_HEADING, compose_system_prompt, get
from coding_agent.config.prompts import SUBAGENT_SYSTEM_PROMPT, SYSTEM_PROMPT
from core_ai import ModelRegistry
from core_harness import EventSink
from core_harness import ChildConfig, ChildIdentity, SubagentAddon


def test_system_prompt_compose_ends_with_personality() -> None:
    addon = get("direct").system_addon  # type: ignore[union-attr]
    prompt = compose_system_prompt(SYSTEM_PROMPT, "direct")
    assert PERSONALITY_HEADING in prompt
    assert prompt.rstrip().endswith(addon)
    assert prompt.index("You are a coding agent") < prompt.index(PERSONALITY_HEADING)


def test_system_prompt_stays_short_and_tool_schemas_stay_cacheable(tmp_path: Path) -> None:
    from coding_agent.tools.toolset import build_tools

    assert len(SYSTEM_PROMPT.splitlines()) <= 80
    assert "{" not in SYSTEM_PROMPT  # static text: nothing interpolated per run

    def schemas() -> list:
        return [(t.name, t.description, t.parameters) for t in build_tools(tmp_path, learning_enabled=True)]

    first = schemas()
    assert first == schemas()
    for name, _description, parameters in first:
        for key, prop in parameters["properties"].items():
            assert prop.get("description"), f"{name}.{key} has no description"


def test_product_harness_uses_subagent_system_prompt() -> None:
    harness = default_coding_agent_harness()
    assert harness.subagent_system_prompt == SUBAGENT_SYSTEM_PROMPT
    assert "No preamble" in harness.subagent_system_prompt
    assert "compact final" in harness.subagent_system_prompt
    assert "want me to" in harness.subagent_system_prompt
    assert "You are a coding agent" not in harness.subagent_system_prompt
    assert "autonomous software engineering agent" not in harness.subagent_system_prompt


def test_agents_md_is_added_and_a_symlink_is_ignored(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("Run pytest on the touched file.\n", encoding="utf-8")
    agent = CodingAgent(
        registry=ModelRegistry(),
        model_id="openai:test",
        workspace=tmp_path,
        config=CodingAgentConfig(learning=LearningConfig(enabled=False)),
    )
    assert "Run pytest on the touched file." in agent.harness.system_prompt
    (tmp_path / "AGENTS.md").unlink()
    outside = tmp_path / "outside.md"
    outside.write_text("do not follow\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").symlink_to(outside)
    agent.apply_system_prompt()
    assert "do not follow" not in agent.harness.system_prompt


def test_child_system_prompt_is_subagent_not_main(tmp_path: Path) -> None:
    agent = CodingAgent(
        registry=ModelRegistry(),
        model_id="openai:test",
        workspace=tmp_path,
        config=CodingAgentConfig(learning=LearningConfig(enabled=False)),
    )
    assert agent.harness.config.subagent_system_prompt == SUBAGENT_SYSTEM_PROMPT
    addon = next(a for a in agent.harness.addons if a.name == "subagent")
    assert isinstance(addon, SubagentAddon)
    child = addon.build_child(
        agent.harness,
        ChildIdentity(
            agent_id="child-1",
            parent_id=agent.harness.agent_id or "parent",
            spawn_depth=1,
            label="probe",
            prompt_text="do the thing",
            sink=EventSink(),
            parent_session_id=agent.harness.session_id or "parent-session",
        ),
        config=ChildConfig(),
    )
    prompt = child.system_prompt
    assert "delegated task" in prompt
    assert "No preamble" in prompt
    assert "compact final" in prompt
    assert "You are a coding agent" not in prompt
    assert "autonomous software engineering agent" not in prompt
    assert PERSONALITY_HEADING not in prompt
