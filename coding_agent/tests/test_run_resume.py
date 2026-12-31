"""Interrupted unattended runs continue with --resume --continue; goal survives compaction."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from coding_agent.addons.persistence.jsonl import JsonlPersistence, sessions_dir
from coding_agent.config.config import ensure_spawn_settings
from coding_agent.config.paths import symphony_dir
from coding_agent.run.cli import continue_interrupted
from core_ai.content import text_from_content
from core_ai.types import StreamEvent
from scripted_registry import ScriptedRegistry

from coding_agent import CodingAgent

GOAL = "GOAL: create done.txt"
NOTE = "previous run was interrupted at"


class Killed(BaseException):
    pass


class KillOnSecondCall(ScriptedRegistry):
    async def stream(self, model_id, messages, tools=None, **kwargs):
        if len(self.calls) == 1:
            raise Killed()
        async for event in super().stream(model_id, messages, tools, **kwargs):
            yield event


SCRIPT = {
    GOAL: [
        [("bash", {"command": "sleep 30", "background": True})],
        [("bash", {"command": "printf ok > done.txt"})],
    ]
}


def _settings(workspace: Path) -> None:
    ensure_spawn_settings(
        workspace,
        overrides={
            "learning": {"enabled": False},
            "harness": {
                "context_limits": {"fake:test-model": 400},
                "context_compact_ratio": 0.05,
                "compaction_keep_recent_tools": 1,
            },
        },
    )


def test_resume_continue_finishes_interrupted_run_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _settings(tmp_path)
    killed = CodingAgent(
        registry=KillOnSecondCall(SCRIPT),  # type: ignore[arg-type]
        model_id="fake:test-model",
        workspace=tmp_path,
        config=ensure_spawn_settings(tmp_path, overrides={"unattended": True}),
    )
    with pytest.raises(Killed):
        asyncio.run(killed.run(GOAL))
    persistence = JsonlPersistence(sessions_dir())
    interrupted = asyncio.run(persistence.load_checkpoint(session_id=killed.session_id))
    assert interrupted.status == "running"
    assert interrupted.metadata["goal"] == GOAL
    ((lost_job, pid),) = interrupted.metadata["background_jobs"].items()
    assert isinstance(pid, int)
    orphan = subprocess.Popen(["sleep", "30"], start_new_session=True)
    metadata = {**interrupted.metadata, "background_jobs": {lost_job: orphan.pid}}
    asyncio.run(persistence.save_checkpoint(checkpoint=interrupted.model_copy(update={"metadata": metadata})))

    registry = ScriptedRegistry({GOAL: SCRIPT[GOAL][1:]})
    monkeypatch.setattr("core_ai.build_default_registry", lambda: registry)
    monkeypatch.setattr("core_ai.default_model_id", lambda _registry, _model: "fake:test-model")
    monkeypatch.setattr("coding_agent.run.cli.has_configured_provider", lambda: True)
    monkeypatch.setattr("coding_agent.run.cli.load_provider_env", lambda _ws: None)

    try:
        assert continue_interrupted(tmp_path) == 0
        assert orphan.wait(timeout=5) == -9
    finally:
        orphan.kill()
    assert (tmp_path / "done.txt").read_text(encoding="utf-8") == "ok"
    out = capsys.readouterr().out
    assert f"continuing interrupted session {killed.session_id}" in out
    assert '"kind": "approval"' in out

    assert registry.calls and all(any(text_from_content(m.content) == GOAL for m in call) for call in registry.calls)
    fresh = JsonlPersistence(sessions_dir())
    assert asyncio.run(fresh.load_compactions(killed.session_id))
    assert any(kind == "auto_decision" for kind, _ in asyncio.run(fresh.load_events(session_id=killed.session_id)))
    notes = [
        [text_from_content(m.content) for m in call if text_from_content(m.content).startswith(NOTE)]
        for call in registry.calls
    ]
    assert len(notes[0]) == 1 and all(len(found) <= 1 for found in notes)
    assert f"background jobs {lost_job} (pid {orphan.pid}) were stopped" in notes[0][0]
    assert notes[0][0].endswith(f"continue toward the original task: {GOAL}")
    done = asyncio.run(fresh.load_checkpoint(session_id=killed.session_id))
    assert done.status == "completed" and done.metadata["goal"] == GOAL

    assert continue_interrupted(tmp_path) == 0
    assert "nothing to continue" in capsys.readouterr().out


class HangAt(ScriptedRegistry):
    """Stops answering once the child has a tool result, as if the process died there."""

    def __init__(self, scripts):
        super().__init__(scripts)
        self.child_working = asyncio.Event()

    async def stream(self, model_id, messages, tools=None, **kwargs):
        if messages[-1].role == "tool":
            if text_from_content(messages[1].content) == "count files":
                self.child_working.set()
            await asyncio.sleep(60)
        async for event in super().stream(model_id, messages, tools, **kwargs):
            yield event


class Counted(ScriptedRegistry):
    async def stream(self, model_id, messages, tools=None, **kwargs):
        if text_from_content(messages[1].content) == "count files":
            yield StreamEvent(type="text_delta", delta="SEVEN FILES")
            yield StreamEvent(type="done")
            return
        async for event in super().stream(model_id, messages, tools, **kwargs):
            yield event


def test_resume_continue_also_continues_a_subagent_that_was_working(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ensure_spawn_settings(tmp_path, overrides={"learning": {"enabled": False}})
    root, left = symphony_dir(), tmp_path / "left"

    async def die() -> str:
        registry = HangAt({
            GOAL: [[("spawn_agent", {"prompt": "count files"})]],
            "count files": [[("bash", {"command": "echo counted >> child.log"})]],
        })
        agent = CodingAgent(
            registry=registry,  # type: ignore[arg-type]
            model_id="fake:test-model",
            workspace=tmp_path,
            config=ensure_spawn_settings(tmp_path, overrides={"unattended": True}),
        )
        run = asyncio.create_task(agent.run(GOAL))
        await asyncio.wait_for(registry.child_working.wait(), 20)
        shutil.copytree(root, left)
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
        await agent.shutdown()
        return agent.session_id

    session_id = asyncio.run(die())
    shutil.rmtree(root)
    shutil.copytree(left, root)
    registry = Counted({})
    monkeypatch.setattr("core_ai.build_default_registry", lambda: registry)
    monkeypatch.setattr("core_ai.default_model_id", lambda _registry, _model: "fake:test-model")
    monkeypatch.setattr("coding_agent.run.cli.has_configured_provider", lambda: True)
    monkeypatch.setattr("coding_agent.run.cli.load_provider_env", lambda _ws: None)

    assert continue_interrupted(tmp_path) == 0
    assert f"continuing interrupted session {session_id}" in capsys.readouterr().out
    assert (tmp_path / "child.log").read_text() == "counted\n"
    saved = asyncio.run(JsonlPersistence(sessions_dir()).load_conversation(session_id=session_id))
    assert any("SEVEN FILES" in text_from_content(message.content) for message in saved)


def test_goal_survives_forced_manual_compaction(tmp_path: Path) -> None:
    _settings(tmp_path)
    agent = CodingAgent(
        registry=ScriptedRegistry({GOAL: [[("bash", {"command": f"echo step{i}"})] for i in range(4)]}),  # type: ignore[arg-type]
        model_id="fake:test-model",
        workspace=tmp_path,
        config=ensure_spawn_settings(
            tmp_path, overrides={"unattended": True, "harness": {"context_compact_ratio": None}}
        ),
    )
    asyncio.run(agent.run(GOAL))
    before, after = asyncio.run(agent.compact_conversation())
    assert after < before
    kept = asyncio.run(agent.persistence.load_conversation(session_id=agent.session_id))
    assert [text_from_content(m.content) for m in kept if m.role == "user"][0] == GOAL
    checkpoint = asyncio.run(agent.persistence.load_checkpoint(session_id=agent.session_id))
    assert checkpoint.metadata["goal"] == GOAL


def test_resume_continue_accepts_failed_checkpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core_harness import Checkpoint

    store = JsonlPersistence(sessions_dir())
    asyncio.run(store.save_checkpoint(checkpoint=Checkpoint(
        session_id="failed-session", turn=0, status="failed", metadata={"goal": GOAL},
    )))
    calls = []
    monkeypatch.setattr("coding_agent.run.cli.run_task", lambda *args, **kwargs: calls.append((args, kwargs)) or 0)
    assert continue_interrupted(tmp_path) == 0
    assert calls[0][1]["session_id"] == "failed-session"
    assert GOAL in calls[0][0][1]


def test_resume_continue_without_sessions_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert continue_interrupted(tmp_path) == 0
    assert "nothing to continue" in capsys.readouterr().out


def test_continue_refuses_while_detached_pid_is_alive(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import os
    import subprocess

    from coding_agent.addons.persistence.files import publish

    from core_harness import Checkpoint

    live = subprocess.Popen(["sleep", "30"], start_new_session=True)
    orphan = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        async def setup() -> None:
            store = JsonlPersistence(sessions_dir())
            await store.save_checkpoint(checkpoint=Checkpoint(
                session_id="s", turn=1, status="running",
                metadata={"goal": "g", "background_jobs": {"job": orphan.pid}},
            ))
            publish(
                store.session_dir("s") / "run.json",
                (json.dumps({"pid": live.pid, "session_id": "s"}) + "\n").encode(),
            )

        asyncio.run(setup())
        assert continue_interrupted(tmp_path) == 1
        os.kill(live.pid, 0)
        os.kill(orphan.pid, 0)
        assert f"detached run pid {live.pid} is still alive" in capsys.readouterr().err
    finally:
        live.kill()
        orphan.kill()


def test_continue_allows_a_dead_detached_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from coding_agent.addons.persistence.files import publish

    from core_harness import Checkpoint

    orphan = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        async def setup() -> None:
            store = JsonlPersistence(sessions_dir())
            await store.save_checkpoint(checkpoint=Checkpoint(
                session_id="s", turn=1, status="running",
                metadata={"goal": "g", "background_jobs": {"job": orphan.pid}},
            ))
            publish(
                store.session_dir("s") / "run.json",
                (json.dumps({"pid": 2**30, "session_id": "s"}) + "\n").encode(),
            )

        asyncio.run(setup())
        monkeypatch.setattr("coding_agent.run.cli.run_task", lambda *_args, **_kwargs: 0)
        assert continue_interrupted(tmp_path) == 0
        assert orphan.wait(timeout=5) == -9
    finally:
        orphan.kill()
