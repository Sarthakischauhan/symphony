"""Spawn-time settings files under ``.symphony/``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from coding_agent.config.config import CodingAgentConfig, ensure_spawn_settings, load_coding_agent_config
from coding_agent.config.paths import spawn_settings_path
from coding_agent.agent import CodingAgent, build_agent
from coding_agent.tui.runtime.sink import TextualEventSink
from core_ai.types import StreamEvent


class QuietRegistry:
    async def stream(self, model_id, messages, tools):
        del model_id, messages, tools
        yield StreamEvent(type="text_delta", delta="ok")
        yield StreamEvent(type="done")


def test_ensure_spawn_settings_writes_complete_file(tmp_path: Path) -> None:
    config = ensure_spawn_settings(tmp_path)
    path = spawn_settings_path(tmp_path)
    assert path.exists()
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["harness"]["max_turns"] is None
    assert payload["harness"]["tool_result_max_chars"] == 32_000
    assert payload["harness"]["context_compact_ratio"] == 0.8
    assert payload["harness"]["compaction_keep_recent_tools"] == 32
    assert payload["learning"]["enabled"] is True
    assert payload["personality"] == "direct"
    assert config.personality == "direct"
    assert config.harness.max_turns is None


def test_ensure_spawn_settings_keeps_user_overrides(tmp_path: Path) -> None:
    path = spawn_settings_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"harness": {"max_turns": 5}}), encoding="utf-8")
    config = ensure_spawn_settings(tmp_path)
    assert config.harness.max_turns == 5
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["harness"]["max_turns"] == 5
    assert saved["harness"]["max_tool_calls"] is None
    # Configurations written by older releases have no theme field.
    assert config.theme == "default"
    assert saved["theme"] == "default"


def test_unknown_file_settings_are_ignored_and_removed(tmp_path: Path) -> None:
    path = spawn_settings_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"future": 1, "tools": {"bash": {"future": 2, "default_timeout_seconds": 42}}}), encoding="utf-8")

    assert load_coding_agent_config(path=path).tools.bash.default_timeout_seconds == 42
    assert "future" in json.loads(path.read_text(encoding="utf-8"))
    assert ensure_spawn_settings(tmp_path).tools.bash.default_timeout_seconds == 42
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert "future" not in saved
    assert "future" not in saved["tools"]["bash"]


def test_invalid_known_settings_and_unknown_overrides_still_fail(tmp_path: Path) -> None:
    path = spawn_settings_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text('{"tools": {"bash": {"default_timeout_seconds": -1}}}', encoding="utf-8")
    with pytest.raises(ValueError):
        ensure_spawn_settings(tmp_path)
    path.write_text('{}', encoding="utf-8")
    with pytest.raises(ValueError):
        ensure_spawn_settings(tmp_path, overrides={"unknown": True})


def test_ensure_spawn_settings_migrates_legacy_values(tmp_path: Path) -> None:
    path = spawn_settings_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "harness": {"spawn_context_tokens": 32000},
                "tools": {
                    "bash": {
                        "default_timeout_seconds": None,
                        "max_timeout_seconds": None,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    config = ensure_spawn_settings(tmp_path)

    assert config.tools.bash.default_timeout_seconds == 30
    assert config.tools.bash.max_timeout_seconds == 120
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert "spawn_context_tokens" not in saved["harness"]
    assert saved["tools"]["bash"]["default_timeout_seconds"] == 30
    assert saved["tools"]["bash"]["max_timeout_seconds"] == 120


def test_load_coding_agent_config_requires_existing_file(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="does not exist"):
        load_coding_agent_config(tmp_path)


def test_coding_agent_accepts_settings_path(tmp_path: Path) -> None:
    settings = tmp_path / "custom.json"
    settings.write_text(
        json.dumps(
            {
                "harness": {"max_turns": 7},
                # Another learning key marks this as an explicit opt-out. A bare
                # ``{"enabled": false}`` is the old default and is turned on.
                "learning": {"enabled": False, "max_lessons": 12},
            }
        ),
        encoding="utf-8",
    )
    agent = CodingAgent(
        registry=QuietRegistry(),  # type: ignore[arg-type]
        model_id="fake:test",
        workspace=tmp_path,
        config=settings,
        tools=[],
    )
    assert agent.harness.max_turns == 7
    assert agent.learning_loop is None
    spawn = json.loads(spawn_settings_path(tmp_path).read_text(encoding="utf-8"))
    assert spawn["harness"]["max_turns"] == 7


def test_build_agent_writes_spawn_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.delenv("OLLAMA_ENABLED", raising=False)
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    monkeypatch.delenv("LOCAL_BASE_URL", raising=False)
    monkeypatch.delenv("LOCAL_API_KEY", raising=False)
    agent = build_agent(
        workspace=tmp_path,
        sink=TextualEventSink(workspace=tmp_path),
        enable_learning=False,
    )
    saved = json.loads(spawn_settings_path(tmp_path).read_text(encoding="utf-8"))
    assert saved["learning"]["enabled"] is False
    assert agent.learning_loop is None
    assert isinstance(agent.config, CodingAgentConfig)
