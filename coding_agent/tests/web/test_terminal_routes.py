"""The terminal client's routes: the command catalog, slash commands as effects, resumed history and tool cards."""

import pytest

from web_harness import Web, open_session, request, start, status_of

pytestmark = pytest.mark.slow


@pytest.fixture
def server(tmp_path, model):
    web = Web(tmp_path, None)
    yield web
    web.close()


def command(web, sid, name, argument="", **extra):
    status, body = request(web, f"/api/sessions/{sid}/command", {"command": name, "argument": argument, **extra})
    assert status == 200, body
    return body["effects"]


def test_the_catalog_lists_commands_models_and_what_is_in_use(server):
    sid = open_session(server)
    status, catalog = request(server, f"/api/sessions/{sid}/catalog")
    assert status == 200
    names = {item["name"] for item in catalog["commands"]}
    assert {"model", "new", "fork", "diff", "help", "quit"} <= names
    assert any(item["usage"] == "/model [model]" for item in catalog["commands"])
    assert catalog["current"]["model"] == "local:web-test"
    assert any(item["id"] == "local:web-test" for item in catalog["models"])
    assert catalog["personalities"]


def test_commands_come_back_as_effects(server):
    sid = open_session(server)
    [help_notice] = command(server, sid, "help")
    assert help_notice["type"] == "notice" and help_notice["text"].startswith("Slash commands\n/model [model]")
    [status] = command(server, sid, "status", metrics={"contextLimit": 1000, "contextLeft": 900, "tokensUsed": 100})
    assert "model     local:web-test" in status["text"] and "900 / 1,000 tokens left" in status["text"]
    assert command(server, sid, "model") == [{"type": "picker", "picker": "model"}]
    chrome, banner = command(server, sid, "model", "local:web-test")
    assert chrome["type"] == "chrome" and banner == {"type": "update", "text": "Model switched to web-test · local:web-test"}
    [unknown] = command(server, sid, "model", "nope")
    assert unknown["tone"] == "warning" and "Unknown model: nope" in unknown["text"]
    assert command(server, sid, "diff")[0] == {"type": "screen", "screen": "diff", "argument": ""}
    assert command(server, sid, "frobnicate")[0]["text"].startswith("Unknown command: /frobnicate")
    assert command(server, sid, "addon", "a timer")[0]["type"] == "prompt"


def test_new_and_fork_switch_the_client_to_another_session(server):
    sid = open_session(server)
    [nothing] = command(server, sid, "fork")
    assert nothing["text"] == "No completed turn to fork from yet."
    assert status_of(server, start(server, sid, "Say hello"))["status"] == "completed"
    switch, forked = command(server, sid, "fork")
    assert switch["type"] == "session" and switch["history"] is True and switch["session_id"] != sid
    assert forked == {"type": "notice", "text": f"Forked · {switch['session_id'][:8]}", "tone": "success"}
    # The fork is held now, and the session it came from was let go.
    assert request(server, f"/api/sessions/{sid}/catalog")[0] == 409
    status, history = request(server, f"/api/sessions/{switch['session_id']}/history")
    assert status == 200
    kinds = [item["kind"] for item in history["items"]]
    assert kinds[0] == "user" and history["items"][0]["text"] == "Say hello" and "assistant" in kinds
    fresh, notice = command(server, switch["session_id"], "new")
    assert fresh["type"] == "session" and fresh["history"] is False and notice["tone"] == "success"


def test_a_tool_card_is_the_textual_card_for_its_record(server):
    sid = open_session(server)
    record = {
        "call_id": "c1", "tool_name": "bash", "arguments": {"command": "echo hi"}, "raw_arguments": "",
        "result": "hi\n", "status": "done", "exit_code": 0, "duration": 0.2, "summary": None,
    }
    status, views = request(server, f"/api/sessions/{sid}/tool", {"record": record, "width": 60})
    assert status == 200
    assert views["views"] == ["Output", "Command", "Arguments"]
    plain = lambda rows: ["".join(part["t"] for part in row) for row in rows]  # noqa: E731
    assert plain(views["title"])[0].startswith("Bash echo hi")
    assert any("hi" in line for line in plain(views["body"]))
    assert plain(views["request"]) == ["$ echo hi"]
