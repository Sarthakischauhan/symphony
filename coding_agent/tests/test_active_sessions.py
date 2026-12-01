"""Active sessions stay out of the resume picker until their process exits."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from coding_agent.addons.persistence.active import (
    active_session_ids,
    claim_session,
    list_active,
)
from coding_agent.tui.screens.resume import load_session_options


def test_claim_and_release_round_trip(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("coding_agent.addons.persistence.active.active_dir", lambda: tmp_path)
    lease = claim_session("session-1", workspace="/work", kind="tui", model_id="openai:test")

    assert lease.session_id == "session-1" and lease.record.pid == os.getpid()
    assert [path.name.split("-")[0] for path in tmp_path.glob("*.json")] == [str(os.getpid())]
    assert active_session_ids() == {"session-1"}

    lease.release()
    lease.release()
    assert active_session_ids() == set()
    assert not list(tmp_path.glob("*.json"))


def test_one_process_holds_many_sessions_but_each_only_once(monkeypatch, tmp_path: Path) -> None:
    """Symphony Web keeps one agent per session in one process."""
    monkeypatch.setattr("coding_agent.addons.persistence.active.active_dir", lambda: tmp_path)
    first = claim_session("sess-A", workspace="/work", kind="web")
    second = claim_session("sess-B", workspace="/work", kind="web")

    assert active_session_ids() == {"sess-A", "sess-B"}
    with pytest.raises(RuntimeError, match="owned by another"):
        claim_session("sess-A", workspace="/work", kind="web")

    first.release()
    assert active_session_ids() == {"sess-B"}
    again = claim_session("sess-A", workspace="/work", kind="web")
    assert active_session_ids() == {"sess-A", "sess-B"}
    again.release()
    second.release()
    assert active_session_ids() == set()


def test_a_session_locked_by_another_process_is_refused(monkeypatch, tmp_path: Path) -> None:
    import subprocess
    import sys

    monkeypatch.setattr("coding_agent.addons.persistence.active.active_dir", lambda: tmp_path)
    holder = subprocess.Popen(
        [
            sys.executable, "-c",
            "import sys; from pathlib import Path; import coding_agent.addons.persistence.active as a; "
            f"a.active_dir = lambda: Path({str(tmp_path)!r}); "
            "a.claim_session('shared', workspace='.', kind='tui'); print('held', flush=True); sys.stdin.read()",
        ],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
        with pytest.raises(RuntimeError, match="owned by another"):
            claim_session("shared", workspace="/work", kind="web")
    finally:
        holder.communicate("")
    claim_session("shared", workspace="/work", kind="web").release()


def test_dead_process_is_pruned(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("coding_agent.addons.persistence.active.active_dir", lambda: tmp_path)
    record = {"session_id": "gone", "pid": 999_999_999, "kind": "run", "workspace": "/work"}
    # Older versions wrote <pid>.json; it is read and pruned the same way.
    (tmp_path / "999999999.json").write_text(json.dumps(record))
    monkeypatch.setattr("coding_agent.resources.usage.process_alive", lambda pid: False)

    assert list_active() == []
    assert not (tmp_path / "999999999.json").exists()


def test_resume_hides_active_sessions(monkeypatch) -> None:
    class Persistence:
        async def list_sessions(self):
            return [
                _session("open-1", "still running"),
                _session("closed-1", "finished work"),
            ]

    monkeypatch.setattr(
        "coding_agent.tui.screens.resume.active_session_ids",
        lambda: {"open-1"},
    )
    options = asyncio.run(load_session_options(Persistence()))
    assert [option.session_id for option in options] == ["closed-1"]

    everything = asyncio.run(load_session_options(Persistence(), closed_only=False))
    assert [option.session_id for option in everything] == ["open-1", "closed-1"]


def test_tui_sessions_move_out_of_the_shared_directory(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    shared = home / ".symphony" / "sessions"
    monkeypatch.setattr(Path, "home", lambda: home)
    # This covers the ~/.symphony fallback, so drop the hermetic SYMPHONY_HOME.
    monkeypatch.delenv("SYMPHONY_HOME")
    from coding_agent.addons.persistence.jsonl import sessions_dir

    tagged = shared / "tui-chat"
    tagged.mkdir(parents=True)
    (tagged / "metadata.json").write_text(json.dumps({"version": 1, "client": "tui"}))
    (tagged / "transcript.jsonl").write_text("{}\n")
    foreign = shared / "zeron-chat"
    foreign.mkdir()
    (foreign / "metadata.json").write_text(json.dumps({"version": 1, "client": "zeron"}))
    plain = shared / "old-chat"
    plain.mkdir()
    (plain / "metadata.json").write_text(json.dumps({"version": 1}))

    target = sessions_dir(client="tui")

    assert target == home / ".symphony" / "tui" / "sessions"
    assert (target / "tui-chat" / "transcript.jsonl").is_file()
    assert not (shared / "tui-chat").exists()
    assert (shared / "zeron-chat").is_dir()
    assert (shared / "old-chat").is_dir()


class _session:  # noqa: N801 - tiny stand-in for SessionSummary
    def __init__(self, session_id: str, first_message: str, client: str = "") -> None:
        self.session_id = session_id
        self.updated_at = "2026-08-12T16:00:00+00:00"
        self.message_count = 2
        self.first_message = first_message
        self.client = client
