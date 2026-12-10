import asyncio

import pytest
from pydantic import ValidationError

from core_harness import EventSink
from coding_agent.tools.toolset import build_tools
from coding_agent.tools.widget import WidgetArgs, WidgetTool


def widget(**extra):
    return {"id": "tuner", "title": "Tuner",
            "blocks": [{"type": "meter", "label": "Load", "value": "{{replicas * 5}}", "unit": "%"}],
            "fields": [{"id": "replicas", "label": "Replicas", "type": "slider", "min": 1, "max": 9, "step": 1,
                        "default": 3}], **extra}


def run(args, sink=None):
    sink = sink or EventSink()
    return sink, asyncio.run(WidgetTool(".").execute(sink=sink, args=args))


def test_show_update_and_remove_emit_events():
    sink, result = run(widget())
    assert "[widget tuner]" in result
    event = sink.events[-1]
    assert event.event_type == "widget_shown"
    assert event.payload["widget"]["actions"] == [{"id": "send", "label": "Send", "tone": None}]
    assert event.payload["widget"]["reset"] is False
    run(widget(reset=True, actions=[{"id": "apply", "label": "Apply", "tone": "primary"}]), sink)
    assert sink.events[-1].payload["widget"]["actions"][0]["id"] == "apply"
    run({"id": "tuner", "remove": True}, sink)
    assert sink.events[-1].event_type == "widget_removed"
    assert sink.events[-1].payload["id"] == "tuner"


def test_display_only_widgets_have_no_actions():
    sink, _ = run({"id": "status", "title": "Status", "blocks": [{"type": "badge", "text": "green"}]})
    assert sink.events[-1].payload["widget"]["actions"] == []


@pytest.mark.parametrize("args", [
    {"id": "x"},
    {"id": "x", "title": "Empty"},
    {"id": "1bad", "title": "T", "blocks": [{"type": "badge", "text": "a"}]},
    widget(actions=[{"id": "a", "label": "A"}, {"id": "a", "label": "B"}]),
    widget(actions=[{"id": "a", "label": "A", "tone": "loud"}]),
    widget(title="bad\x1b[2J"),
])
def test_rejects_bad_widgets(args):
    with pytest.raises(ValidationError):
        WidgetArgs.model_validate(args)


def test_widget_is_a_registered_tool():
    assert "widget" in {tool.name for tool in build_tools(".")}
