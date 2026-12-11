import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from core_harness import UiComponentSpec
from core_harness.extensions import AddonRecorder

from coding_agent.addons.ui.catalog import UiCatalog, user_components
from coding_agent.addons.ui.components import UiComponent
from coding_agent.config.config import CodingAgentConfig
from coding_agent.tools.generate_ui import GenerateUiArgs, GenerateUiFailed, GenerateUiTool
from coding_agent.tools.toolset import build_tools


class Interaction:
    def __init__(self, answer: str = "") -> None:
        self.answer = answer
        self.asked: list[dict[str, Any]] = []

    async def request_user_input(self, question: str, choices: list[str], metadata: dict[str, Any]) -> str:
        self.asked.append({"question": question, "metadata": metadata})
        return self.answer


class Sink:
    def __init__(self, answer: str = "") -> None:
        self.interaction = Interaction(answer)
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def emit(self, kind: Any, payload: dict[str, Any]) -> None:
        self.events.append((str(getattr(kind, "value", kind)), payload))


def spec(**elements: Any) -> dict[str, Any]:
    return {"root": next(iter(elements)), "elements": elements}


def run(tool: GenerateUiTool, sink: Sink | None, **args: Any) -> str:
    return asyncio.run(tool.execute(sink=sink, args=args))


def test_components_expand_into_parts_with_props_and_slots() -> None:
    catalog = UiCatalog()
    out = catalog.expand(spec(
        box={"type": "Panel", "props": {"title": "Deploy"}, "children": ["note"], "visible": {"$state": "/open"}},
        note={"type": "Text", "props": {"content": "hi"}},
    ))
    box = out["elements"]["box"]
    assert box["type"] == "Stack" and box["props"]["title"] == "Deploy" and box["props"]["tone"] == "muted"
    assert box["children"] == ["note"] and box["visible"] == {"$state": "/open"}
    choice = catalog.expand(spec(pick={"type": "Choice", "props": {"items": [{"value": "a", "label": "A"}]}}))
    elements = choice["elements"]
    assert elements["pick"]["children"] == ["pick.list", "pick.go"]
    assert elements["pick.list"]["props"]["value"] == {"$bindState": "/choice"}
    assert elements["pick.go"]["on"]["press"]["params"]["result"] == {"$state": "/choice"}
    assert "label" not in elements["pick.list"]["props"] or elements["pick.list"]["props"]["label"] == ""


def test_expand_rejects_unknown_types_loops_and_control_characters() -> None:
    with pytest.raises(ValueError, match="unknown type 'Nope'"):
        UiCatalog().expand(spec(a={"type": "Nope"}))
    with pytest.raises(ValueError, match="control characters"):
        UiCatalog().expand(spec(a={"type": "Text", "props": {"content": "\x1b[2J"}}))
    loop = UiComponent("Loop", "made of itself", spec(x={"type": "Loop"}))
    with pytest.raises(ValueError, match="expand more than"):
        UiCatalog(lambda: [loop]).expand(spec(a={"type": "Loop"}))


def test_user_addons_register_components_that_cannot_shadow_parts() -> None:
    recorder = AddonRecorder()
    recorder.register_ui_component("Kpi", spec(k={"type": "Stat", "props": {"value": {"$prop": "n"}}}),
                                   description="A KPI", props={"n": "the number"})
    recorder.register_ui_component("Slider", spec(k={"type": "Text"}))
    with pytest.raises(ValueError, match="duplicate"):
        recorder.register_ui_component("Kpi", spec(k={"type": "Text"}))
    with pytest.raises(TypeError):
        recorder.register_ui_component("Bad", {"root": "x", "elements": {}})
    usable = user_components(recorder.ui_components)
    assert [component.name for component in usable] == ["Kpi"]
    catalog = UiCatalog(lambda: usable)
    assert "Kpi: A KPI Props: n (the number)." in catalog.describe()
    assert catalog.expand(spec(a={"type": "Kpi", "props": {"n": 4}}))["elements"]["a"]["props"] == {"value": 4}
    assert isinstance(recorder.ui_components[0], UiComponentSpec)


def test_args_need_a_spec_unless_removing() -> None:
    with pytest.raises(ValueError, match="spec is required"):
        GenerateUiArgs(title="x")
    with pytest.raises(ValueError, match="remove needs the id"):
        GenerateUiArgs(remove=True)
    GenerateUiArgs(id="panel", remove=True)


def test_shows_live_and_removes_by_id(tmp_path: Path) -> None:
    tool, sink = GenerateUiTool(str(tmp_path)), Sink()
    send = spec(go={"type": "Button", "props": {"label": "Apply"}, "on": {"press": {"action": "send", "params": {"name": "apply"}}}})
    with pytest.raises(GenerateUiFailed, match="send action needs an id"):
        run(tool, sink, title="Tuner", spec=send)
    reply = run(tool, sink, title="Tuner", spec=send, id="tuner")
    assert "[ui tuner]" in reply
    kind, payload = sink.events[-1]
    assert kind == "ui_shown" and payload["id"] == "tuner" and payload["spec"]["elements"]["go"]["type"] == "Button"
    assert run(tool, sink, id="tuner", remove=True) == "Closed interface tuner."
    assert sink.events[-1] == ("ui_removed", {"id": "tuner", "tool_call_id": ""})


def test_waiting_returns_the_answer(tmp_path: Path) -> None:
    ask = spec(ask={"type": "Confirm", "props": {"question": "Deploy?"}})
    sink = Sink('{"result": "confirm", "state": {}}')
    reply = run(GenerateUiTool(str(tmp_path)), sink, title="Deploy", spec=ask, wait=True)
    assert json.loads(reply) == {"result": "confirm", "state": {}}
    metadata = sink.interaction.asked[0]["metadata"]
    assert metadata["ui_spec"]["elements"]["ask.yes"]["type"] == "Button" and metadata["ui_title"] == "Deploy"
    assert json.loads(run(GenerateUiTool(str(tmp_path)), Sink("ship it"), title="D", spec=ask, wait=True)) == {"answer": "ship it"}
    with pytest.raises(GenerateUiFailed, match="no human"):
        run(GenerateUiTool(str(tmp_path), unattended=True), Sink(), title="D", spec=ask, wait=True)
    with pytest.raises(GenerateUiFailed, match="exit action"):
        run(GenerateUiTool(str(tmp_path)), Sink(), title="D", spec=spec(t={"type": "Text"}), wait=True)


def test_schema_lists_parts_and_current_components(tmp_path: Path) -> None:
    extra: list[UiComponent] = []
    tool = GenerateUiTool(str(tmp_path), catalog=UiCatalog(lambda: extra))
    assert "Slider (" in tool.get_schema()["description"] and "Confirm:" in tool.get_schema()["description"]
    extra.append(UiComponent("Kpi", "A KPI", spec(k={"type": "Stat"})))
    assert "Kpi: A KPI" in tool.get_schema()["description"]


def test_offered_only_to_clients_that_draw_it(tmp_path: Path) -> None:
    names = {tool.name for tool in build_tools(str(tmp_path))}
    assert "generate_ui" not in names and "widget" not in names and "show_ui" not in names
    assert "generate_ui" in {tool.name for tool in build_tools(str(tmp_path), generative_ui=True)}
    assert "generative_ui" not in CodingAgentConfig().model_dump()


def test_the_example_addon_registers_a_usable_component() -> None:
    import importlib.util

    path = Path(__file__).resolve().parents[2] / "docs" / "addons" / "example" / "addon.py"
    module_spec = importlib.util.spec_from_file_location("example_addon", path)
    assert module_spec is not None and module_spec.loader is not None
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    recorder = AddonRecorder()
    module.setup(recorder)
    usable = user_components(recorder.ui_components)
    out = UiCatalog(lambda: usable).expand(spec(s={"type": "ServiceHealth", "props": {"name": "api", "status": "success"}}))
    assert out["elements"]["s.badge"]["props"] == {"label": "success", "tone": "success"}
    module.dispose()
