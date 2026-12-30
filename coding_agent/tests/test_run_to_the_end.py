"""``symphony run`` finishes what it started: background work and cut-off replies."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from coding_agent.config.config import ensure_spawn_settings
from coding_agent.config.paths import spawn_settings_path
from coding_agent.run import cli
from core_ai.types import StreamEvent
from scripted_registry import ScriptedRegistry, first_user_text


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    ensure_spawn_settings(tmp_path, overrides={"learning": {"enabled": False}})
    monkeypatch.setattr(cli, "has_configured_provider", lambda: True)
    monkeypatch.setattr(cli, "load_provider_env", lambda _workspace: None)
    monkeypatch.setattr("core_ai.default_model_id", lambda _registry, _model: "fake:test-model")

    def start(registry: ScriptedRegistry, task: str) -> int:
        monkeypatch.setattr("core_ai.build_default_registry", lambda: registry)
        return cli.run_task(tmp_path, task)

    return start


def test_a_background_subagent_finishes_before_the_run_does(run: Any, tmp_path: Path, capsys: Any) -> None:
    registry = ScriptedRegistry({
        "TASK": [[("spawn_agent", {"prompt": "CHILD", "label": "builder"})]],
        "CHILD": [[("bash", {"command": "sleep 0.3; echo built > artifact.txt"})]],
    })

    assert run(registry, "TASK") == 0

    assert (tmp_path / "artifact.txt").read_text() == "built\n"
    last = [call for call in registry.calls if first_user_text(call) == "TASK"][-1]
    assert "Subagent builder" in str(last[-1].content) and "completed" in str(last[-1].content)
    assert "waiting_for_children" in capsys.readouterr().out


@pytest.mark.parametrize(("on_close", "finished"), [("wake", True), ("notify", False)])
def test_only_a_job_that_wakes_the_agent_holds_the_run_open(run: Any, tmp_path: Path, on_close: str, finished: bool) -> None:
    job = {"command": "sleep 1; echo ok > built.txt", "background": True, "on_close": on_close}

    assert run(ScriptedRegistry({"TASK": [[("bash", job)]]}), "TASK") == 0
    assert (tmp_path / "built.txt").exists() is finished


def test_a_reply_that_stays_cut_off_fails_the_run_and_can_be_continued(run: Any, tmp_path: Path, capsys: Any) -> None:
    class CutOff(ScriptedRegistry):
        async def stream(self, model_id, messages, tools=None, **kwargs):
            self.calls.append(list(messages))
            yield StreamEvent(type="text_delta", delta="half ")
            yield StreamEvent(type="incomplete", incomplete_reason="max_output_tokens")
            yield StreamEvent(type="done")

    registry = CutOff({})
    assert run(registry, "TASK") == 1
    out, err = capsys.readouterr()
    assert len(registry.calls) == 1 + cli.REPLY_CONTINUATIONS
    assert "half half half half" in out and "max_output_tokens" in err

    found = asyncio.run(cli.interrupted_session(cli.JsonlPersistence(cli.sessions_dir())))
    assert found is not None and found[1].metadata["goal"] == "TASK"


def test_the_settings_file_keeps_the_interactive_defaults(run: Any, tmp_path: Path) -> None:
    assert run(ScriptedRegistry({}), "TASK") == 0

    saved = json.loads(spawn_settings_path(tmp_path).read_text())["harness"]
    assert (saved["wait_for_background"], saved["max_reply_continuations"], saved["max_outage_seconds"]) == (
        False, None, None)
