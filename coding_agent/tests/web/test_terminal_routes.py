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


def screen(web, sid, name, action="", state=None, columns=112, rows=34):
    path = f"/api/sessions/{sid}/screen" if sid else "/api/screen"
    status, body = request(web, path, {"screen": name, "columns": columns, "rows": rows, "state": state or {},
                                       "action": action})
    assert status == 200, body
    return body


def texts(page):
    """Every row the page draws, as plain text."""
    rows = ["".join(part["t"] for part in op["row"]) for op in page["ops"] if op["op"] == "text"]
    if page["scroll"]:
        rows += ["".join(part["t"] for part in line) for line in page["scroll"]["lines"]]
    return rows


def test_screens_come_back_as_pages_the_client_draws(server):
    sid = open_session(server)
    context = screen(server, sid, "context")["page"]
    assert context["backdrop"] == {"dim": 0.52}
    # The Textual pane: 82% of 112 columns by 78% of 34 rows, centered.
    border = next(op for op in context["ops"] if op["op"] == "border")
    assert (border["x"], border["y"], border["columns"], border["rows"]) == (10, 4, 91, 26)
    assert any(row.strip().startswith("Skills  ·") for row in texts(context))
    assert {"x": 95, "y": 6, "columns": 3, "rows": 1, "action": "close"} in context["hits"]
    learning = screen(server, sid, "learning", "tab:1")
    assert learning["state"]["tab"] == 1 and learning["page"]["keys"]["left"] == "tab:0"
    assert any("Session archive" in row for row in texts(screen(server, sid, "session")["page"]))
    assert screen(server, sid, "diff", "next")["page"]["keys"]["n"] == "next"
    assert screen(server, sid, "context", "close") == {"close": True, "effects": []}


def test_the_theme_picker_previews_and_restores_the_palette(server):
    sid = open_session(server)
    opened = screen(server, sid, "theme")
    assert any(row.strip().startswith("Theme  ·  ↑↓ preview") for row in texts(opened["page"]))
    closed = screen(server, sid, "theme", "cancel", state=opened["state"])
    assert closed["close"] is True and closed["effects"][0]["type"] == "palette"
    assert closed["effects"][0]["colors"]["background"] == "#0a0a0a"


def test_the_provider_wizard_walks_its_steps_on_the_server(server):
    sid = open_session(server)
    pick = screen(server, sid, "login")
    assert any(row.strip() == "Add a provider" for row in texts(pick["page"]))
    method = screen(server, sid, "login", "choose", state=pick["state"])
    assert method["state"]["step"] == "method"
    assert any(row.strip().startswith("› Sign in with ChatGPT") for row in texts(method["page"]))
    back = screen(server, sid, "login", "back", state=method["state"])
    assert back["state"]["step"] == "pick"
    assert screen(server, sid, "login", "back", state=back["state"])["close"] is True


def test_the_resume_picker_needs_no_session(server):
    sid = open_session(server)
    assert status_of(server, start(server, sid, "Say hello"))["status"] == "completed"
    # A session a live window holds is left out, as Textual's picker does; closing it lists it.
    assert not any("Say hello" in row for row in texts(screen(server, None, "resume")["page"]))
    assert request(server, f"/api/sessions/{sid}/close", {"session_id": sid})[0] == 200
    picker = screen(server, None, "resume")["page"]
    assert any("Say hello" in row for row in texts(picker))
    chosen = screen(server, None, "resume", "choose")
    assert chosen["close"] is True and chosen["effects"][0]["type"] == "resume"
    assert screen(server, None, "resume", "close")["effects"] == [{"type": "quit"}]
