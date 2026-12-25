"""Symphony Web's prompt images and sandboxed artifact files."""

import http.client
import uuid

import pytest
from coding_agent.addons.artifacts.kinds import ArtifactKind
from coding_agent.addons.artifacts.store import ArtifactIndex
from coding_agent.addons.persistence.jsonl import sessions_dir
from coding_agent.web.routes import Attachment, stage_attachments
from web_harness import PNG, events, open_session, request, start, status_of


def test_stage_attachments_validates_and_writes_images(tmp_path):
    [path] = stage_attachments([Attachment(media_type="image/png", data_url=f"data:image/png;base64,{PNG}")], tmp_path)
    assert path.endswith(".png") and open(path, "rb").read().startswith(b"\x89PNG")
    for bad in (
        [Attachment(media_type="text/plain", data_url="data:text/plain;base64,aGk=")],
        [Attachment(media_type="image/png", data_url="data:image/jpeg;base64,aGk=")],
        [Attachment(media_type="image/png", data_url="data:image/png;base64,***")],
    ):
        with pytest.raises(ValueError):
            stage_attachments(bad, tmp_path)
    assert len(list(tmp_path.iterdir())) == 1


@pytest.mark.slow
def test_prompt_images_reach_the_agent_as_staged_files(web):
    sid = open_session(web)
    bad = {"message": "look", "attachments": [{"media_type": "image/svg+xml", "data_url": "data:,"}]}
    assert request(web, f"/api/sessions/{sid}/runs", bad)[0] == 400
    image = {"media_type": "image/png", "data_url": f"data:image/png;base64,{PNG}", "filename": "a.png"}
    assert request(web, f"/api/sessions/{sid}/runs", {"message": "look", "attachments": [image] * 9})[0] == 422
    assert request(web, f"/api/sessions/{uuid.uuid4()}/runs", {"message": "look", "attachments": [image]})[0] == 409
    status, accepted = request(web, f"/api/sessions/{sid}/runs", {"message": "look", "attachments": [image]})
    assert status == 202, accepted
    assert accepted["events_url"] == f"/api/runs/{accepted['run_id']}/events"
    assert status_of(web, accepted["run_id"])["status"] == "completed"
    # The saved transcript keeps the image with its text, for a refresh to show.
    [turn] = [m for m in request(web, f"/api/sessions/{sid}")[1]["messages"] if m["role"] == "user"]
    assert [part["type"] for part in turn["content"]] == ["text", "image"]
    # A slash command takes no images.
    status, accepted = request(web, f"/api/sessions/{sid}/runs", {"message": "/status", "attachments": [image]})
    state = status_of(web, accepted["run_id"])
    assert state["status"] == "failed" and "image attachments" in state["error"]


def artifact_request(web, path, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=10)
    conn.request("GET", path, headers=headers or {})
    response = conn.getresponse()
    body = response.read()
    conn.close()
    return response.status, response.headers, body


@pytest.mark.slow
def test_artifact_files_are_sandboxed_and_cannot_traverse(web):
    tmp_path = web.workspace
    site = tmp_path / ".symphony/artifacts/site"
    site.mkdir(parents=True)
    (site / "index.html").write_text("<script>document.title='x'</script>")
    (site / "app.css").write_text("body{}")
    (site / "pages").mkdir()
    (site / "pages/about.html").write_text("<h1>About</h1>")
    sid = str(uuid.uuid4())
    saved, _ = ArtifactIndex(sessions_dir(client="web"), tmp_path).present(
        sid, str(site / "index.html"), ArtifactKind.HTML, "Site"
    )
    assert saved is not None
    root = web.artifact_base
    base = f"{root}/{sid}/{saved.id}"

    status, headers, body = artifact_request(web, f"{base}/index.html", {"Sec-Fetch-Site": "cross-site"})
    assert status == 200 and body.startswith(b"<script>")
    assert headers["Content-Type"].startswith("text/html")
    policy = headers["Content-Security-Policy"]
    assert policy.startswith("sandbox allow-scripts;") and "allow-same-origin" not in policy
    assert f"frame-ancestors {web.origin}" in policy and "connect-src 'none'" in policy
    assert artifact_request(web, f"{base}/app.css")[1]["Content-Type"].startswith("text/css")
    status, headers, body = artifact_request(web, f"{base}/pages/about.html")
    assert status == 200 and body == b"<h1>About</h1>"
    assert headers["Content-Security-Policy"] == policy
    for extension in ("ttf", "otf"):
        (site / f"local.{extension}").write_bytes(b"font data")
        status, _, body = artifact_request(web, f"{base}/local.{extension}")
        assert status == 200 and body == b"font data"

    (tmp_path / "secret.txt").write_text("secret")
    for path in [
        f"{base}/../../../../../secret.txt",
        f"{base}/%2e%2e/%2e%2e/manifest.json/../../x",
        f"{base}/v1",
        f"{root}/{sid}/..%2f..%2f/index.html",
    ]:
        assert artifact_request(web, path)[0] in {400, 403, 404, 422}, path
    assert artifact_request(web, f"/artifacts/{web.token}/{sid}/{saved.id}/index.html")[0] == 403
    assert artifact_request(web, f"{base}/index.html", {"Host": "evil.example"})[0] == 403
    assert artifact_request(web, f"{root}/not-a-uuid/x/a")[0] == 422


@pytest.mark.slow
def test_session_artifacts_come_from_the_run(web):
    sid = open_session(web)
    run = start(web, sid, "write a csv")
    assert status_of(web, run)["status"] == "completed"
    assert "artifact_created" in [kind for _, kind, _ in events(web, run)]
    status, listed = request(web, f"/api/sessions/{sid}/artifacts")
    assert status == 200 and listed["base"] == f"{web.artifact_base}/{sid}"
    [artifact] = listed["artifacts"]
    assert (artifact["kind"], artifact["title"], artifact["entry"]) == ("csv", "table.csv", "table.csv")
    status, _, body = artifact_request(web, f"{listed['base']}/{artifact['id']}/{artifact['entry']}")
    assert status == 200 and body == b"a,b\n1,2\n"
    assert request(web, f"/api/sessions/{sid}/artifacts", headers={"X-Symphony-Token": "bad"})[0] == 403
