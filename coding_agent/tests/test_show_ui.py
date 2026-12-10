"""show_ui: json-render specs the native client draws in the chat, and the answers a waiting one returns."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from coding_agent.config.config import ensure_spawn_settings
from coding_agent.tools.show_ui import ShowUiArgs, ShowUiFailed, ShowUiTool
from coding_agent.tools.toolset import build_tools

ACTIVITY = {"verb": "Showing", "reason": "Pick a target"}


def spec(button=True):
    elements = {
        "root": {"type": "Stack", "props": {"border": "rounded"}, "children": ["list", "go"] if button else ["list"]},
        "list": {"type": "Listbox", "props": {"items": [{"value": "a", "label": "A"}], "value": {"$bindState": "/pick"}},
                 "children": []},
        "go": {"type": "Button", "props": {"label": "Go"}, "on": {"press": {"action": "exit", "params": {"result": "go"}}},
               "children": []},
    }
    if not button:
        del elements["go"]
    return {"root": "root", "state": {"pick": "a"}, "elements": elements}


def test_specs_are_checked_before_anything_is_drawn():
    assert ShowUiArgs(title="Pick", spec=spec(), wait=True).wait is True
    with pytest.raises(ValidationError, match="unknown type 'Slider'"):
        ShowUiArgs(title="x", spec={"root": "r", "elements": {"r": {"type": "Slider", "props": {}, "children": []}}})
    with pytest.raises(ValidationError, match="children that are not element keys"):
        ShowUiArgs(title="x", spec={"root": "r", "elements": {"r": {"type": "Stack", "children": ["gone"]}}})
    with pytest.raises(ValidationError, match="spec.root 'nope'"):
        ShowUiArgs(title="x", spec={"root": "nope", "elements": {"r": {"type": "Text", "children": []}}})
    with pytest.raises(ValidationError, match="wait needs a Button"):
        ShowUiArgs(title="x", spec=spec(button=False), wait=True)


def test_a_card_to_look_at_returns_at_once(tmp_path: Path):
    tool = ShowUiTool(str(tmp_path))
    result = asyncio.run(tool.execute(sink=None, args={"title": "Status", "spec": spec(), "activity": ACTIVITY}))
    assert result == "Shown to the user: Status"


def test_a_waiting_card_returns_what_the_user_did(tmp_path: Path):
    asked = {}

    async def request_user_input(question, choices, metadata):
        asked.update(question=question, choices=choices, metadata=metadata)
        return json.dumps({"result": "go", "state": {"pick": "a"}})

    sink = SimpleNamespace(interaction=SimpleNamespace(request_user_input=request_user_input))
    tool = ShowUiTool(str(tmp_path))
    result = asyncio.run(tool.run(title="Pick", spec=spec(), wait=True, sink=sink))
    assert json.loads(result) == {"result": "go", "state": {"pick": "a"}}
    assert asked["question"] == "Pick" and asked["metadata"]["ui_spec"] == spec()

    async def typed(question, choices, metadata):
        return "staging please"

    # A client that cannot draw the card asks in words; the typed answer comes back as text.
    sink.interaction.request_user_input = typed
    assert json.loads(asyncio.run(tool.run(title="Pick", spec=spec(), wait=True, sink=sink))) == {"answer": "staging please"}
    with pytest.raises(ShowUiFailed, match="no human is watching"):
        asyncio.run(ShowUiTool(str(tmp_path), unattended=True).run(title="Pick", spec=spec(), wait=True, sink=sink))


def test_only_a_client_that_draws_cards_offers_the_tool(tmp_path: Path):
    assert "show_ui" not in [tool.name for tool in build_tools(tmp_path)]
    assert "show_ui" in [tool.name for tool in build_tools(tmp_path, generative_ui=True)]
    # The flag is runtime-only: it survives resolving the config but is never written to config.json.
    config = ensure_spawn_settings(tmp_path, overrides={"generative_ui": True})
    assert ensure_spawn_settings(tmp_path, config=config).generative_ui is True
    assert "generative_ui" not in json.loads(Path(config_path(tmp_path)).read_text())


def config_path(workspace: Path) -> Path:
    from coding_agent.config.config import spawn_settings_path

    return spawn_settings_path(workspace)
