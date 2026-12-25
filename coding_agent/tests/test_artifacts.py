from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from coding_agent.addons.artifacts.kinds import ArtifactKind
from coding_agent.addons.artifacts.store import ArtifactIndex
from coding_agent.agent import CodingAgent
from coding_agent.config.config import CodingAgentConfig, LearningConfig
from coding_agent.protocols.requests import artifact_get, artifact_list
from coding_agent.tui import transcript as artifact_row
from scripted_registry import ScriptedRegistry

from core_harness import EventSink


def test_explicit_presentation(tmp_path: Path) -> None:
    path = ".symphony/artifacts/site/index.html"
    show = ("create_artifact", {"path": path, "kind": "html", "title": "Site"})
    script = [
        [("write_file", {"path": "unrelated.csv", "content": "id"})],
        [("write_file", {"path": path, "content": "first"})],
        [show],
        [("write_file", {"path": path, "content": "second"})],
        [show],
    ]
    sink = EventSink()
    agent = CodingAgent(
        registry=ScriptedRegistry({"build": script}),
        model_id="fake:test-model",
        workspace=tmp_path,
        sink=sink,
        config=CodingAgentConfig(
            learning=LearningConfig(enabled=False), unattended=True
        ),
    )
    asyncio.run(agent.run("build"))

    events = [(event.event_type, dict(event.payload)) for event in sink.events
              if event.event_type.startswith("artifact_")]
    assert [(name, body["title"], body["version"]) for name, body in events] == [
        ("artifact_created", "Site", 1),
        ("artifact_updated", "Site", 2),
    ]
    site = events[0][1]
    assert events[1][1]["id"] == site["id"]
    assert site["path"] == str(tmp_path / path)
    assert len(artifact_list(agent, "r1", agent.session_id)["artifacts"]) == 1
    got = artifact_get(agent, "r2", agent.session_id, site["id"])
    assert Path(got["path"]).read_text() == "second"
    assert not list(agent.artifacts.directory(agent.session_id).rglob("*.html"))
    (tmp_path / path).unlink()
    with pytest.raises(ValueError):
        artifact_get(agent, "r2", agent.session_id, site["id"])


@pytest.mark.parametrize("source", ["index.html", ".symphony/artifacts/index.html",
                                    ".symphony/artifacts/site/../../../index.html", "other/index.html"])
def test_rejects_misplaced_entries(tmp_path: Path, source: str) -> None:
    entry = tmp_path / source
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text("unsafe")
    with pytest.raises(ValueError):
        ArtifactIndex(tmp_path / "sessions", tmp_path).present("s", source, ArtifactKind.HTML, "")


def test_rechecks_links_when_serving(tmp_path: Path) -> None:
    index = ArtifactIndex(tmp_path / "sessions", tmp_path)
    path = tmp_path / ".symphony/artifacts/site/index.html"
    path.parent.mkdir(parents=True)
    path.write_text("page")
    row, _ = index.present("s", str(path), ArtifactKind.HTML, "")
    secret = tmp_path / "secret.html"
    secret.write_text("secret")
    path.unlink()
    path.symlink_to(secret)
    with pytest.raises(ValueError):
        index.file("s", row.id, row.entry)
    with pytest.raises(ValueError):
        index.present("s", str(path), ArtifactKind.HTML, "")


def test_tui_artifact_row_opens_the_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(artifact_row, "open_url", opened.append)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    entry = tmp_path / "s" / "artifacts" / "a" / "v1" / "index.html"
    row = artifact_row.ArtifactRow("site", "html · v1", entry)
    assert row.archive_text() == f"Artifact: site ({entry})"
    assert artifact_row.display_path(entry) == "~/s/artifacts/a/v1/index.html"

    class Click:
        stopped = False

        def stop(self) -> None:
            self.stopped = True

    click = Click()
    row.on_click(click)
    assert opened == [entry.as_uri()] and click.stopped


@pytest.fixture
def legacy_site(tmp_path: Path):
    index = ArtifactIndex(tmp_path / "sessions", tmp_path)
    directory = index.directory("session")
    key = "0123456789abcdef"
    folder = directory / key
    (folder / "v1").mkdir(parents=True)
    (folder / "v1/index.html").write_text("first")
    (folder / "v2/assets").mkdir(parents=True)
    (folder / "v2/index.html").write_text("second")
    (folder / "v2/assets/site.css").write_text("body{}")
    (folder / "v2/assets/link.css").symlink_to(folder / "v1/index.html")
    (folder / "manifest.json").write_text("{}")
    row = {
        "id": key, "kind": "html", "entry": "v2/index.html", "version": 2,
        "title": "Site", "source": "site", "size": 6, "mime": "text/html",
        "tool_call_id": "", "created_at": "", "updated_at": "", "sha256": "0" * 64,
    }
    (directory / "index.json").write_text(json.dumps({"artifacts": [row]}))
    return index, key


def test_legacy_links_still_open(legacy_site):
    index, key = legacy_site
    assert index.file("session", key, "v1/index.html").read_text() == "first"
    for path in ("manifest.json", "v1/../manifest.json", "v2/assets/link.css", "v3/index.html"):
        with pytest.raises(ValueError):
            index.file("session", key, path)


def test_legacy_stdio_lists_latest_site_files(legacy_site):
    index, key = legacy_site
    result = artifact_get(SimpleNamespace(artifacts=index), "request", "session", key)
    assert result["files"] == ["assets/site.css", "index.html"]
    assert Path(result["path"]).read_text() == "second"


def test_live_site_lists_only_servable_assets(tmp_path: Path):
    index = ArtifactIndex(tmp_path / "sessions", tmp_path)
    site = tmp_path / ".symphony/artifacts/site"
    expected = ["app.css", "assets/chart.svg", "assets/main.js", "fonts/a.ttf", "fonts/b.otf", "index.html", "pages/other.html"]
    for name in [*expected, "secret.json", ".hidden/x.css", "node_modules/lib.js"]:
        path = site / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    (site / "link.js").symlink_to(site / "assets/main.js")
    (site / "alias").symlink_to(site / "assets", target_is_directory=True)
    row, _ = index.present("s", str(site / "index.html"), ArtifactKind.HTML, "")
    agent = SimpleNamespace(artifacts=index)
    assert artifact_get(agent, "r", "s", row.id)["files"] == expected
    for name in expected:
        assert index.file("s", row.id, name).read_text() == name
    data, _ = index.present("s", str(site / "secret.json"), ArtifactKind.JSON, "")
    assert artifact_get(agent, "r", "s", data.id)["files"] == ["secret.json"]
