"""Server mode as the Symphony app uses it: bearer token, sandbox sessions, diffs, approvals and pull requests."""

import asyncio
import http.client
import json
import logging
import stat
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest
from coding_agent.config.config import SandboxConfig
from coding_agent.sandbox.pull_requests import GitHubError
from coding_agent.sandbox.workspaces import E2BWorkspaces
from coding_agent.web.access import BearerToken, server_origin
from coding_agent.web.server import main
from coding_agent.web.stream import HEARTBEAT, with_heartbeat
from coding_agent.web.tokens import TokenError, read_token, write_token
from web_harness import Web

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fake_e2b import FakeSandboxes, git, make_origin  # noqa: E402

ORIGIN = "https://box.example.ts.net"


class Client:
    def __init__(self, web: Web, token: str) -> None:
        self.web, self.token = web, token

    def headers(self, extra=None):
        return {"Host": "box.example.ts.net", "Authorization": f"Bearer {self.token}", **(extra or {})}

    def call(self, method, path, body=None, headers=None, timeout=20):
        conn = http.client.HTTPConnection("127.0.0.1", self.web.port, timeout=timeout)
        fields = self.headers(headers)
        if body is not None:
            fields["Content-Type"] = "application/json"
        conn.request(method, path, json.dumps(body) if body is not None else None, fields)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        return response.status, json.loads(raw) if raw else None, dict(response.headers)

    def get(self, path):
        return self.call("GET", path)[:2]

    def post(self, path, body=None):
        return self.call("POST", path, body or {})[:2]

    def open(self, **body):
        status, data = self.post("/api/sessions", body)
        assert status == 200, data
        return data["session_id"]

    def run(self, sid, message):
        status, data = self.post("/api/runs", {"message": message, "session_id": sid})
        assert status == 202, data
        return data["run_id"]

    def summary(self, sid):
        found = self.listed(sid)
        assert found, f"{sid} is not listed"
        return found

    def listed(self, sid):
        return next((item for item in self.get("/api/sessions")[1] if item["session_id"] == sid), {})

    def until(self, sid, predicate, timeout=15):
        deadline = time.monotonic() + timeout
        while not predicate(item := self.listed(sid)):
            assert time.monotonic() < deadline, item
            time.sleep(0.05)
        return item


class FakeGitHub:
    def __init__(self, base, newer=()) -> None:
        self.calls, self.base, self.newer, self.failing = [], base, newer, ""

    async def call(self, tool, **arguments):
        if tool == self.failing:
            raise GitHubError(f"GitHub {tool} failed: no")
        self.calls.append((tool, arguments))
        if tool == "list_commits":
            return [{"sha": sha} for sha, _ in self.newer] + [{"sha": self.base}]
        if tool == "get_commit":
            return {"files": [{"filename": name} for name in dict(self.newer)[arguments["sha"]]]}
        if tool == "create_pull_request":
            return {"id": "1", "url": "https://github.com/octo/demo/pull/7"}
        return {}

    def named(self, tool):
        return [arguments for name, arguments in self.calls if name == tool]


@pytest.fixture
def token_file(tmp_path):
    path = tmp_path / "config" / "token"
    write_token(path)
    return path


@pytest.fixture
def local(tmp_path, model, static, token_file):
    folder = tmp_path / "work"
    folder.mkdir()
    web = Web(folder, static, origin=ORIGIN, access=BearerToken(token_file))
    yield Client(web, read_token(token_file))
    web.close()


@pytest.fixture
def sandboxes(tmp_path):
    return FakeSandboxes(tmp_path / "sandbox", origin=make_origin(tmp_path / "origin"))


@pytest.fixture
def remote(tmp_path, model, static, token_file, sandboxes):
    def open_workspaces(store):
        return E2BWorkspaces(
            SandboxConfig(allowed_repos=["octo/demo"]), store,
            sandboxes=sandboxes, executor_options=sandboxes.executor_options,
        )

    web = Web(tmp_path, static, origin=ORIGIN, access=BearerToken(token_file), open_workspaces=open_workspaces)
    yield Client(web, read_token(token_file))
    web.close()


def test_server_mode_needs_the_bearer_token(local, web):
    for headers in ({"Authorization": ""}, {"Authorization": "Bearer wrong"}, {"Authorization": "Bearer nön".encode()}):
        for method, path, body in (("GET", "/api/info", None), ("POST", "/api/sessions", {}), ("GET", "/api/models", None)):
            status, data, sent = local.call(method, path, body, headers)
            assert status == 401 and sent["www-authenticate"].startswith("Bearer")
            assert local.token not in json.dumps(data)
    assert local.call("GET", f"/api/info?token={local.token}", headers={"Authorization": ""})[0] == 401
    assert local.call("GET", "/api/info", headers={"Authorization": "", "X-Symphony-Token": local.token})[0] == 401
    assert local.get("/api/info")[0] == 200
    assert local.call("GET", "/api/info", headers={"Origin": ORIGIN})[0] == 200
    for refused in ({"Origin": "https://evil.example"}, {"Host": "evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
        assert local.call("GET", "/api/info", headers=refused)[0] == 403
    loopback = Client(web, web.token)
    assert loopback.call("GET", "/api/info", headers={"Host": f"127.0.0.1:{web.port}"})[0] == 403


def test_token_rotation_applies_at_once_and_stays_private(local, token_file, capsys):
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert main(["token", "new", "--token-file", str(token_file)]) == 0
    output = capsys.readouterr()
    fresh = read_token(token_file)
    assert output.out.strip() == fresh and fresh not in output.err
    assert local.get("/api/info")[0] == 401
    assert Client(local.web, fresh).get("/api/info")[0] == 200
    token_file.chmod(0o644)
    with pytest.raises(TokenError, match="chmod 600"):
        read_token(token_file)
    assert Client(local.web, fresh).get("/api/info")[0] == 503


@pytest.mark.parametrize("arguments", [
    ["--host", "0.0.0.0"],
    ["--token-file", "/tmp/x"],
    ["--server-origin", "http://box.example.ts.net"],
    ["--server-origin", "https://box.example.ts.net/path"],
    ["--executor", "e2b", "--workspace", "."],
])
def test_unsafe_option_combinations_are_refused(arguments):
    with pytest.raises(SystemExit) as stopped:
        main([*arguments, "--no-browser"])
    assert stopped.value.code == 2


def test_server_origin_is_normalized():
    assert server_origin("https://Box.Example.ts.net:443/") == ORIGIN


def test_heartbeat_fills_quiet_streams_only():
    async def frames():
        yield "one"
        await asyncio.sleep(0.12)
        yield "two"

    async def collect():
        return [frame async for frame in with_heartbeat(frames(), 0.05)]

    found = asyncio.run(collect())
    assert found[0] == "one" and found[-1] == "two"
    assert found.count(HEARTBEAT) == len(found) - 2 >= 1 and HEARTBEAT.startswith(":")


@pytest.mark.slow
def test_local_server_mode_lists_diffs_and_deletes_a_session(local, caplog):
    caplog.set_level(logging.DEBUG)
    work = local.web.workspace
    git(work, "init", "--quiet", "--initial-branch=main")
    (work / "a.txt").write_text("one\n")
    git(work, "add", "-A")
    git(work, "commit", "--quiet", "-m", "first")
    info = local.get("/api/info")[1]
    assert info["capabilities"] == ["diff", "delete"] and info["branch"] == "main" and "allowed_repos" not in info
    assert local.post("/api/sessions", {"repo": "octo/demo"})[0] == 422

    sid = local.open()
    local.run(sid, "write a file\nsecond line")
    item = local.until(sid, lambda item: "diff" in item)
    assert item["title"] == "write a file" and item["status"] == "done" and item["owned"]
    assert item["branch"] == "main" and item["model"] == "local:web-test" and item["diff"] == {"added": 1, "removed": 0}
    status, diff = local.get(f"/api/sessions/{sid}/diff")
    assert status == 200 and diff["base"] == git(work, "rev-parse", "HEAD")
    [changed] = diff["files"]
    assert set(changed) == {"path", "status", "added", "removed", "patch"} and changed["status"] == "A"
    assert "+Web works" in changed["patch"]

    assert local.post(f"/api/sessions/{sid}/pull_request", {})[0] == 409
    assert local.call("DELETE", f"/api/sessions/{sid}")[0] == 204
    assert local.call("DELETE", f"/api/sessions/{sid}")[0] == 404
    assert local.get(f"/api/sessions/{sid}/diff")[0] == 404
    assert local.get("/api/sessions")[1] == []
    assert (work / "web-result.txt").exists()
    assert local.token not in caplog.text


@pytest.mark.slow
def test_delete_stops_a_running_session(local):
    sid = local.open()
    local.run(sid, "slow task")
    local.until(sid, lambda item: item.get("status") == "running")
    assert local.call("DELETE", f"/api/sessions/{sid}")[0] == 204
    assert local.get("/api/sessions")[1] == []
    assert not local.web.backend.store.session_dir(sid).exists()


@pytest.mark.slow
def test_each_session_works_in_its_own_sandbox(remote, sandboxes):
    info = remote.get("/api/info")[1]
    assert info["allowed_repos"] == ["octo/demo"] and {"repos", "diff", "delete"} <= set(info["capabilities"])
    assert remote.post("/api/sessions", {"repo": "other/repo"})[0] == 422
    sid = remote.open(repo="octo/demo", branch="main")
    remote.run(sid, "write a file")
    item = remote.until(sid, lambda item: "diff" in item)
    assert (item["repo"], item["branch"], item["status"]) == ("octo/demo", "main", "done")
    assert (sandboxes.workspace / "web-result.txt").read_text() == "Web works\n"
    assert [changed["path"] for changed in remote.get(f"/api/sessions/{sid}/diff")[1]["files"]] == ["web-result.txt"]
    status, forked = remote.post(f"/api/sessions/{sid}/fork")
    assert status == 200 and len(sandboxes.live) == 2
    assert remote.summary(forked["payload"]["session_id"])["repo"] == "octo/demo"
    assert remote.call("DELETE", f"/api/sessions/{sid}")[0] == 204
    assert sandboxes.killed == ["sbx1"]


def ask(remote, sid, body=None):
    found = {}

    def post():
        found["answer"] = remote.post(f"/api/sessions/{sid}/pull_request", body)

    thread = threading.Thread(target=post)
    thread.start()
    sink = remote.web.backend.sessions[sid].sink
    deadline = time.monotonic() + 15
    question = None
    while question is None:
        assert thread.is_alive() and time.monotonic() < deadline, found
        asked = [event.payload for event in list(sink.stream.events) if event.event_type == "question_asked"]
        question = next((item for item in asked if item["request_id"] in sink.interaction.pending), None)
        time.sleep(0.02)
    return thread, question, found


def answer(remote, question, value):
    path = f"/api/runs/{question['server_run_id']}/answer"
    assert remote.post(path, {"request_id": question["request_id"], "value": value})[0] == 204


@pytest.fixture
def changed(remote):
    sid = remote.open()
    remote.run(sid, "write a file")
    remote.until(sid, lambda item: "diff" in item)
    return sid


def connect(remote, sid, **options):
    github = FakeGitHub(remote.web.backend.sessions[sid].workspace.base, **options)
    remote.web.backend.open_github = lambda agent: github
    return github


@pytest.mark.slow
def test_pull_request_leaves_the_sandbox_only_after_approval(remote, sandboxes, changed):
    github = connect(remote, changed)
    assert "pull_request" in remote.get("/api/info")[1]["capabilities"]

    thread, question, found = ask(remote, changed)
    assert remote.summary(changed)["status"] == "needs_approval" and github.calls == []
    assert question["kind"] == "approval" and question["choices"] == ["Allow once", "Deny"]
    assert "octo/demo" in question["question"] and "web-result.txt" in question["question"]
    answer(remote, question, "Deny")
    thread.join(15)
    assert found["answer"][0] == 409 and github.calls == []
    assert remote.summary(changed)["status"] == "done"

    thread, question, found = ask(remote, changed, {"title": "Add it", "body": "Why"})
    (sandboxes.workspace / "web-result.txt").write_text("changed after the question\n")
    answer(remote, question, "Allow once")
    thread.join(15)
    branch = f"symphony/{changed[:8]}"
    assert found["answer"] == (200, {"url": "https://github.com/octo/demo/pull/7", "number": 7, "branch": branch})
    assert github.named("create_branch") == [{"owner": "octo", "repo": "demo", "branch": branch, "from_branch": "main"}]
    [push] = github.named("push_files")
    assert push["files"] == [{"path": "web-result.txt", "content": "Web works\n"}] and push["message"] == "Add it"


@pytest.mark.slow
def test_second_pull_request_updates_the_first_and_undoes_dropped_files(remote, sandboxes, changed):
    github = connect(remote, changed)
    (sandboxes.workspace / "app.py").write_text("edited\n")
    thread, question, _ = ask(remote, changed)
    answer(remote, question, "Allow once")
    thread.join(15)
    git(sandboxes.workspace, "checkout", "--", "app.py")
    (sandboxes.workspace / "web-result.txt").unlink()
    (sandboxes.workspace / "README.md").unlink()
    thread, question, found = ask(remote, changed)
    assert question["question"].startswith("Update the pull request")
    answer(remote, question, "Allow once")
    thread.join(15)
    assert found["answer"][0] == 200 and len(github.named("create_pull_request")) == 1
    assert len(github.named("create_branch")) == 1
    assert github.named("push_files")[-1]["files"] == [{"path": "app.py", "content": "print('one')\nprint('two')\n"}]
    assert sorted(call["path"] for call in github.named("delete_file")) == ["README.md", "web-result.txt"]


@pytest.mark.slow
def test_pull_request_failures_are_reported_and_can_be_retried(remote, sandboxes, changed):
    github = connect(remote, changed, newer=[("f" * 40, ["web-result.txt"])])
    thread, question, found = ask(remote, changed)
    answer(remote, question, "Allow once")
    thread.join(15)
    assert found["answer"][0] == 409 and "newer changes to web-result.txt" in found["answer"][1]["detail"]
    assert not github.named("create_branch")

    github = connect(remote, changed)
    github.failing = "create_pull_request"
    thread, question, found = ask(remote, changed)
    answer(remote, question, "Allow once")
    thread.join(15)
    assert found["answer"][0] == 502
    github.failing = ""
    thread, question, found = ask(remote, changed)
    answer(remote, question, "Allow once")
    thread.join(15)
    assert found["answer"][0] == 200 and len(github.named("create_branch")) == 1

    (sandboxes.workspace / "logo.bin").write_bytes(b"\0\1")
    status, data = remote.post(f"/api/sessions/{changed}/pull_request")
    assert status == 409 and "binary" in data["detail"]
    assert remote.post(f"/api/sessions/{uuid.uuid4()}/pull_request")[0] == 404
