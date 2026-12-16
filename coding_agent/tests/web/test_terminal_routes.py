"""The terminal client's routes: the command catalog, slash commands as effects, resumed history and tool cards."""

import asyncio
import threading
import time

import pytest
from core_ai.models.registry import ModelCatalog, list_models, register_model
from core_ai.models.types import ModelInfo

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


@pytest.mark.parametrize("offline", [False, True])
def test_catalog_refreshes_automatically_without_blocking_startup(tmp_path, model, monkeypatch, offline):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr("core_ai.models.registry.model_catalog", ModelCatalog(list_models()))
    started = threading.Event()
    release = threading.Event()
    calls = []
    model_id = "openai:catalog-refresh-test"

    async def refresh(providers):
        if "openai" not in providers:
            return 0
        calls.append(providers)
        started.set()
        if not await asyncio.to_thread(release.wait, 15):
            raise AssertionError("test did not release catalog refresh")
        if offline:
            raise OSError("offline")

        register_model(ModelInfo(id="catalog-refresh-test", provider="openai", api="responses", release_date="2099-01-01"))
        return 1

    monkeypatch.setattr("coding_agent.web.server.refresh_models", refresh)
    web = Web(tmp_path, None, model=None, client="tui")
    try:
        assert started.wait(5), "refresh should start without opening a session"
        opened: list[str] = []
        opener = threading.Thread(target=lambda: opened.append(open_session(web)))
        opener.start()
        time.sleep(0.2)
        release.set()
        opener.join(20)
        assert opened, "session did not open after catalog discovery"
        sid = opened[0]
        path = f"/api/sessions/{sid}/catalog"
        status, bundled = request(web, path)
        assert status == 200
        status, session = request(web, f"/api/sessions/{sid}")
        assert status == 200
        assert (session["model"] == model_id) is not offline
        assert (model_id in {item["id"] for item in bundled["models"]}) is not offline
        status, fresh = request(web, f"{path}?wait_for_refresh=true")
        assert status == 200
        assert (model_id in {item["id"] for item in fresh["models"]}) is not offline
        status, public_catalog = request(web, "/api/models")
        assert status == 200
        openai = next(provider for provider in public_catalog["providers"] if provider["id"] == "openai")
        assert (model_id in {item["id"] for item in openai["models"]}) is not offline
        assert len(calls) == 1
        if not offline:
            chrome, _ = command(web, sid, "model", model_id)
            assert chrome["model"] == model_id
    finally:
        release.set()
        web.close()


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


def screen(web, sid, name, action="", state=None, columns=112, rows=34, argument=""):
    path = f"/api/sessions/{sid}/screen" if sid else "/api/screen"
    status, body = request(web, path, {"screen": name, "columns": columns, "rows": rows, "state": state or {},
                                       "action": action, "argument": argument})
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


def test_the_tool_details_drawer_switches_views_searches_and_copies(server):
    import json

    sid = open_session(server)
    record = json.dumps({"call_id": "c1", "tool_name": "bash", "arguments": {"command": "echo hi && echo there"},
                         "result": "Exit code: 0\nhi\nthere", "status": "done", "exit_code": 0, "duration": 0.2})
    opened = screen(server, sid, "tool", argument=record)
    page = opened["page"]
    assert page["backdrop"] == {"dim": 0.45}
    shown = texts(page)
    assert any("DONE" in row for row in shown)
    assert page["keys"]["tab"] == "tab" and page["keys"]["1"] == "view:0"
    tabs = [hit for hit in page["hits"] if hit["action"].startswith("view:")]
    assert len(tabs) >= 2
    second = screen(server, sid, "tool", "tab", state=opened["state"], argument=record)
    assert second["state"]["view"] == 1 and second["page"]["scroll"]["reset"] is True
    searching = screen(server, sid, "tool", "search", state=second["state"], argument=record)
    assert searching["page"]["input"] is not None and searching["page"]["keys"] == {"enter": "find", "escape": "find"}
    found = screen(server, sid, "tool", "find", state={**searching["state"], "value": "there"}, argument=record)
    lines = ["".join(part["t"] for part in line) for line in found["page"]["scroll"]["lines"]]
    assert any("there" in line for line in lines) and not any(line.strip() == "hi" for line in lines)
    copied = screen(server, sid, "tool", "copy", state=found["state"], argument=record)
    assert copied["effects"][0]["type"] == "copy" and "echo hi" in copied["effects"][0]["text"]


def test_subagent_routes_and_the_list_screen(server):
    sid = open_session(server)
    status, body = request(server, f"/api/sessions/{sid}/children", {"action": "restore"})
    assert status == 200 and body == {"children": []}
    status, body = request(server, f"/api/sessions/{sid}/children", {"action": "thread", "child_id": "nope"})
    assert status == 200 and body["thread"] is None and body["effects"][0]["tone"] == "warning"
    status, body = request(server, f"/api/sessions/{sid}/children", {"action": "message", "child_id": "nope", "text": "hi"})
    assert status == 200 and body["effects"][0]["type"] == "notice"
    listed = screen(server, sid, "subagents")
    assert any("No child sessions yet." in row for row in texts(listed["page"]))
    assert listed["page"]["keys"]["enter"] == "open"
    dashboard = screen(server, sid, "dashboard")
    assert dashboard["page"]["keys"]["enter"] == "open"


def test_steering_needs_a_run_in_progress(server):
    sid = open_session(server)
    status, body = request(server, f"/api/sessions/{sid}/steer", {"text": "also check the tests"})
    assert status == 200 and body == {"accepted": False}


def test_image_and_paste_pages_show_what_a_chip_hides(server, tmp_path):
    import json

    sid = open_session(server)
    image = tmp_path / "shot.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x02\x00\x00\x00\x03\x08\x02\x00\x00\x00"
                      b"\x00\x00\x00\x00\x00\x00\x00\x00IEND\xaeB`\x82")
    shown = texts(screen(server, sid, "image", argument=json.dumps({"filename": "shot.png", "path": str(image)}))["page"])
    assert any("shot.png" in row and "2×3" in row for row in shown)
    assert any("2 × 3 px" in row for row in shown)
    pasted = texts(screen(server, sid, "paste", argument="line one\nline two")["page"])
    assert any(row.strip() == "line two" for row in pasted)


def test_onboarding_runs_the_provider_wizard_before_any_session(server):
    pick = screen(server, None, "login")
    assert any(row.strip() == "Add a provider" for row in texts(pick["page"]))
    closed = screen(server, None, "login", "close", state=pick["state"])
    assert closed["close"] is True and closed["effects"][0]["type"] == "onboarded"


def test_the_update_question_is_a_page_before_any_session(server):
    asked = screen(server, None, "update", argument="0.0.15 0.0.16")
    shown = texts(asked["page"])
    assert "A NEW VERSION IS READY" in shown and any("Installed 0.0.15   ·   Latest 0.0.16" in row for row in shown)
    declined = screen(server, None, "update", "down", state=asked["state"], argument="0.0.15 0.0.16")
    assert screen(server, None, "update", "choose", state=declined["state"], argument="0.0.15 0.0.16")["effects"] == [
        {"type": "update_answer", "accept": False}]
    assert screen(server, None, "update", "choose", argument="0.0.15 0.0.16")["effects"][0]["accept"] is True


def test_cost_artifacts_and_task_count(server, tmp_path):
    import json

    sid = open_session(server)
    status, body = request(server, f"/api/sessions/{sid}/tasks")
    assert status == 200 and body == {"tasks": 0}
    cost = texts(screen(server, sid, "cost", argument=json.dumps({"openai:gpt-5": 0.42, "local:small": 0.01}))["page"])
    assert "Session cost" in cost
    assert any(row.startswith("gpt-5") and "$0.42" in row for row in cost) and any("total" in row for row in cost)
    entry = tmp_path / "artifacts" / "a1" / "v2" / "index.html"
    artifacts = screen(server, sid, "artifacts", argument=json.dumps(
        [{"title": "Report", "detail": "page · v2", "path": str(entry), "id": "a1"}]))["page"]
    shown = texts(artifacts)
    assert any("Artifact: Report  page · v2" in row for row in shown)
    assert {"x": artifacts["hits"][-1]["x"], "action": "open:0"}.items() <= artifacts["hits"][-1].items()
