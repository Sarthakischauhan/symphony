"""``symphony run`` reports how a run ended."""

from __future__ import annotations

from pathlib import Path

import pytest
from coding_agent.run import cli

from core_harness import HarnessConfig, HarnessLimitExceeded, HarnessResult, ToolCall


class _Agent:
    session_id = "session-run"

    def __init__(self, outcome: HarnessResult | Exception) -> None:
        self.outcome = outcome
        self.harness = type("H", (), {"model_id": "fake:test-model", "config": HarnessConfig()})()

    async def run(self, task: str) -> HarnessResult:
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome

    async def wait_for_learning(self) -> None: ...

    async def shutdown(self) -> None: ...


def _run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: HarnessResult | Exception) -> int:
    monkeypatch.setattr(cli, "has_configured_provider", lambda: True)
    monkeypatch.setattr(cli, "load_provider_env", lambda _workspace: None)
    monkeypatch.setattr(cli, "build_agent", lambda **_kwargs: _Agent(outcome))
    return cli.run_task(tmp_path, "go")


def test_limit_keeps_the_partial_output(monkeypatch, tmp_path, capsys) -> None:
    error = HarnessLimitExceeded("max_cost_usd", 2, 1, "Harness exceeded max_cost_usd=1")
    error.result = HarnessResult(output_text="half done", messages=[], stop_reason="limit")

    assert _run(monkeypatch, tmp_path, error) == 1

    out, err = capsys.readouterr()
    assert "half done" in out
    assert "run stopped at a limit: Harness exceeded max_cost_usd=1" in err


def test_a_call_waiting_for_approval_is_not_success(monkeypatch, tmp_path, capsys) -> None:
    paused = HarnessResult(output_text="", messages=[], stop_reason="approval_required",
                           approvals=[ToolCall(id="c1", name="deploy", arguments={})])

    assert _run(monkeypatch, tmp_path, paused) == 1
    assert "deploy needs approval" in capsys.readouterr().err
