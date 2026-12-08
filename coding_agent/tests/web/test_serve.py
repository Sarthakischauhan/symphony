"""`symphony` as a local server and a terminal client: finding the client, attach URLs, the headless API and its welcome facts."""

import stat
from pathlib import Path

import pytest

from coding_agent import serve
from coding_agent.serve import LocalServer, client_command, parse_attach_url
from coding_agent.welcome_art import LOGO
from web_harness import Web, open_session, request, start, status_of


def _executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_client_command_prefers_the_override_then_a_compiled_client(tmp_path, monkeypatch):
    source, packaged = tmp_path / "native-tui", tmp_path / "pkg" / "symphony-tui"
    monkeypatch.delenv(serve.CLIENT_ENV, raising=False)
    monkeypatch.setattr(serve.shutil, "which", lambda name: None)
    assert client_command(source, packaged) is None
    built = _executable(source / "dist" / "symphony-tui")
    assert client_command(source, packaged) == [str(built)]
    _executable(packaged)
    assert client_command(source, packaged) == [str(packaged)]
    monkeypatch.setenv(serve.CLIENT_ENV, "/opt/custom-tui")
    assert client_command(source, packaged) == ["/opt/custom-tui"]


def test_client_command_runs_the_typescript_only_on_node_24(tmp_path, monkeypatch):
    source = tmp_path / "native-tui"
    (source / "src").mkdir(parents=True)
    (source / "src" / "main.ts").write_text("")
    (source / "node_modules" / "tui").mkdir(parents=True)
    monkeypatch.delenv(serve.CLIENT_ENV, raising=False)
    monkeypatch.setattr(serve.shutil, "which", lambda name: "/usr/bin/node")
    monkeypatch.setattr(serve, "_node_major", lambda node: 22)
    assert client_command(source, tmp_path / "none") is None
    monkeypatch.setattr(serve, "_node_major", lambda node: 24)
    assert client_command(source, tmp_path / "none") == ["/usr/bin/node", str(source / "src" / "main.ts")]


def test_attach_url_takes_the_token_from_the_fragment_or_the_environment():
    assert parse_attach_url("http://127.0.0.1:4096/#abc", env={}) == ("http://127.0.0.1:4096", "abc")
    assert parse_attach_url("http://127.0.0.1:4096", env={serve.TOKEN_ENV: "t"}) == ("http://127.0.0.1:4096", "t")
    with pytest.raises(ValueError, match="token"):
        parse_attach_url("http://127.0.0.1:4096", env={})
    # The server checks the exact loopback Host, and the token goes over plain HTTP.
    for url in ("http://localhost:4096/#t", "https://127.0.0.1:4096/#t", "http://10.0.0.2:4096/#t"):
        with pytest.raises(ValueError, match="127.0.0.1"):
            parse_attach_url(url, env={})


def test_local_server_hands_the_client_its_origin_and_token(tmp_path, model):
    server = LocalServer(tmp_path, "local:web-test")
    try:
        env = server.client_env()
        assert env[serve.URL_ENV] == server.origin and env[serve.TOKEN_ENV] == server.token
        assert server.origin.startswith("http://127.0.0.1:") and server.url == f"{server.origin}/#{server.token}"
        # Terminal sessions are the TUI's, so `symphony --resume` lists them.
        assert server.server.backend.client == "tui"
    finally:
        server.listener.close()


@pytest.fixture
def headless(tmp_path, model):
    server = Web(tmp_path, None)
    yield server
    server.close()


@pytest.mark.slow
def test_a_headless_server_serves_the_api_and_no_page(headless):
    status, _ = request(headless, "/")
    assert status == 404
    sid = open_session(headless)
    status, welcome = request(headless, f"/api/sessions/{sid}/welcome")
    assert status == 200
    assert welcome["art"] == list(LOGO) and welcome["model"] == "local:web-test"
    assert welcome["agents_md"] is False and welcome["skills"] >= 0 and "personality" in welcome
    assert status_of(headless, start(headless, sid, "Say hello"))["status"] == "completed"


@pytest.mark.slow
def test_the_welcome_facts_need_a_held_session(headless):
    import uuid

    assert request(headless, f"/api/sessions/{uuid.uuid4()}/welcome")[0] == 409
