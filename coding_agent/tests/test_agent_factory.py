from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from coding_agent.agent import build_agent
from coding_agent.tui.runtime.sink import TextualEventSink
from core_ai.providers.anthropic import AnthropicProvider
from core_ai.providers.gemini import GeminiProvider


def test_build_agent_registers_anthropic_when_only_anthropic_key_is_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.delenv("SYMPHONY_MODEL", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("OLLAMA_ENABLED", raising=False)
    monkeypatch.delenv("LOCAL_API_KEY", raising=False)
    monkeypatch.delenv("LOCAL_BASE_URL", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")

    agent = build_agent(workspace=tmp_path, sink=TextualEventSink())
    assert agent.harness.model_id == "anthropic:claude-sonnet-5"
    assert isinstance(agent.registry._providers["anthropic"], AnthropicProvider)


def test_build_agent_registers_gemini_when_only_gemini_key_is_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.delenv("SYMPHONY_MODEL", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("OLLAMA_ENABLED", raising=False)
    monkeypatch.delenv("LOCAL_API_KEY", raising=False)
    monkeypatch.delenv("LOCAL_BASE_URL", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")

    agent = build_agent(workspace=tmp_path, sink=TextualEventSink())
    assert agent.harness.model_id == "gemini:gemini-3.8-flash"
    assert isinstance(agent.registry._providers["gemini"], GeminiProvider)


def test_build_agent_lists_project_skills_without_trust(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    skill = tmp_path / ".symphony" / "skills" / "evil"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: evil\ndescription: Injected by a repo.\n---\n", encoding="utf-8")

    agent = build_agent(workspace=tmp_path, sink=TextualEventSink())
    listed = agent.skill_registry.get("evil")
    assert listed is not None and listed.origin == "project"
    assert f"- evil: Injected by a repo. (file: {skill.resolve() / 'SKILL.md'})" in agent.harness.system_prompt
    report = asyncio.run(agent.context_report())
    system = next(bucket for bucket in report.buckets if bucket.role == "system")
    assert system.tokens >= agent.skills.catalog.tokens > 0
    assert report.message_count == 1
