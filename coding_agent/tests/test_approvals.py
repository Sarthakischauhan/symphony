"""Approval policy is product rules, not TUI rendering."""

import asyncio
from pathlib import Path

import pytest
from coding_agent.addons.approvals import (
    ALLOW_ALWAYS,
    ALLOW_ONCE,
    DENY,
    ApprovalAddon,
    ApprovalPolicy,
)
from coding_agent.config.config import ApprovalConfig, CodingAgentConfig
from scripted_registry import ScriptedRegistry, first_user_text

from coding_agent import CodingAgent
from core_harness import EventSink


def test_bash_and_overwrite_and_broad_patch_need_prompts(tmp_path: Path) -> None:
    (tmp_path / "existing.txt").write_text("old", encoding="utf-8")
    policy = ApprovalPolicy(tmp_path)
    config = ApprovalConfig()
    assert "ls" in policy.prompt_for(config, "bash", {"command": "ls"})
    assert "Overwrite" in policy.prompt_for(
        config, "write_file", {"path": "existing.txt"}
    )
    assert "Overwrite" in policy.prompt_for(
        config, "generate_image", {"path": "existing.txt", "prompt": "a cat"}
    )
    assert policy.prompt_for(config, "write_file", {"path": "new.txt"}) == ""
    assert policy.prompt_for(
        config,
        "patch",
        {"path": "existing.txt", "old_str": "x" * 500, "new_str": "y"},
    )
    assert (
        policy.prompt_for(
            config,
            "patch",
            {"path": "existing.txt", "old_str": "old", "new_str": "new"},
        )
        == ""
    )
    assert policy.prompt_for(config, "read_file", {"path": "existing.txt"}) == ""


def test_always_allow_mode_never_prompts(tmp_path: Path) -> None:
    policy = ApprovalPolicy(tmp_path)
    config = ApprovalConfig(mode="always_allow")
    assert policy.prompt_for(config, "bash", {"command": "rm -rf /"}) == ""
    allowed, promote = policy.interpret(config, DENY)
    assert allowed is True
    assert promote is False


def test_interpret_allow_once_always_and_deny(tmp_path: Path) -> None:
    policy = ApprovalPolicy(tmp_path)
    config = ApprovalConfig()
    assert policy.interpret(config, ALLOW_ONCE) == (True, False)
    assert policy.interpret(config, ALLOW_ALWAYS) == (True, True)
    assert policy.interpret(config, DENY) == (False, False)
    assert policy.interpret(config, "yes") == (True, False)
    assert policy.interpret(config, "") == (False, False)


def test_approval_addon_without_a_policy_adds_no_child_gate(tmp_path: Path) -> None:
    addon = ApprovalAddon(tmp_path, EventSink())
    assert addon.fork_for_child(None) is None


@pytest.mark.parametrize("mode", ["ask", "always_allow"])
def test_deny_rules_bind_children_of_an_interactive_session(tmp_path: Path, mode: str) -> None:
    (tmp_path / "keep").mkdir()
    registry = ScriptedRegistry({
        "PARENT": [[("spawn_agent", {"prompt": "CHILD", "background": False})]],
        "CHILD": [[("bash", {"command": "cd . && (rm -rf keep)"})], [("bash", {"command": "echo child-ran > out.txt"})]],
    })
    sink = EventSink()
    agent = CodingAgent(
        registry=registry, model_id="fake:test", workspace=tmp_path, sink=sink,  # type: ignore[arg-type]
        config=CodingAgentConfig(approvals=ApprovalConfig(mode=mode, deny=["bash:rm -rf*"])),
    )
    assert agent.unattended is False
    asyncio.run(agent.run("PARENT"))

    (child_calls,) = [
        [str(m.content) for m in messages if m.role == "tool"]
        for messages in registry.calls
        if first_user_text(messages) == "CHILD" and sum(m.role == "tool" for m in messages) == 2
    ]
    assert "denied by rule 'bash:rm -rf*'" in child_calls[0]
    assert (tmp_path / "keep").is_dir()
    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == "child-ran\n"
    assert not [event for event in sink.events if event.event_type == "question_asked"]
    denied = [event.payload for event in sink.events if event.event_type == "auto_decision"]
    assert [(item["tool"], item["decision"]) for item in denied] == [("bash", "deny")]


def test_always_allow_is_agent_state_for_any_client(tmp_path: Path) -> None:
    from core_harness import HumanInteraction

    async def scenario() -> tuple[ApprovalAddon, EventSink]:
        sink = EventSink()
        sink.interaction = HumanInteraction(sink)
        addon = ApprovalAddon(tmp_path, sink, approvals=ApprovalConfig())
        first = asyncio.create_task(addon.before_tool(tool_name="bash", arguments={"command": "ls"}))
        await asyncio.sleep(0)
        (asked,) = [e.payload for e in sink.events if e.event_type == "question_asked"]
        sink.interaction.answer(asked["request_id"], ALLOW_ALWAYS)
        assert await first is None
        assert await addon.before_tool(tool_name="bash", arguments={"command": "pwd"}) is None
        return addon, sink

    addon, sink = asyncio.run(scenario())
    assert addon.approvals.mode == "always_allow"
    assert [e.event_type for e in sink.events] == ["question_asked", "config_changed"]
    assert sink.events[-1].payload == {"approvals": {"mode": "always_allow"}}
