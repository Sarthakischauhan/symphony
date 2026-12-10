import asyncio
import json

import pytest
from pydantic import ValidationError

from core_harness.events import EventSink, HumanInteraction
from coding_agent.tools.generative_ui import GenerativeUIArgs, GenerativeUITool, validate_submission
from coding_agent.tools.toolset import build_tools


def form():
    return {"title": "Rollout", "fields": [
        {"id": "rate", "label": "Rate", "type": "slider", "min": 0, "max": 100, "step": 5, "default": 10},
        {"id": "notes", "label": "Notes", "type": "text", "required": False},
        {"id": "region", "label": "Region", "type": "select", "options": [{"label": "US", "value": "us"}]},
    ]}


def test_form_round_trip(tmp_path):
    async def run():
        sink = EventSink()
        sink.interaction = HumanInteraction(sink)
        task = asyncio.create_task(GenerativeUITool(str(tmp_path)).execute(sink=sink, args=form()))
        await asyncio.sleep(0)
        event = sink.events[0]
        assert event.event_type == "question_asked"
        payload = event.payload
        assert payload["kind"] == "generative_ui"
        assert payload["ui"]["fields"][0]["step"] == 5
        assert sink.interaction.answer(payload["request_id"], json.dumps({"rate": 15, "region": "us"}))
        assert json.loads(await task) == {"values": {"rate": 15, "region": "us"}}
    asyncio.run(run())


@pytest.mark.parametrize("answer", ['{}', '{"rate": 16, "region":"us"}', '{"rate": true, "region":"us"}',
                                    '{"rate": 15, "region":"other"}', '{"rate": 15, "region":"us", "extra":1}', ''])
def test_invalid_submission(answer):
    with pytest.raises(ValueError):
        validate_submission(GenerativeUIArgs.model_validate(form()), answer)


def test_invalid_schema_and_unattended(tmp_path):
    data = form()
    data["fields"][0]["default"] = 12
    with pytest.raises(ValidationError):
        GenerativeUIArgs.model_validate(data)
    data = form()
    data["title"] = "bad\x1b[31m"
    with pytest.raises(ValidationError):
        GenerativeUIArgs.model_validate(data)
    assert "generative_ui" in {tool.name for tool in build_tools(tmp_path)}
    with pytest.raises(ValueError, match="no human"):
        asyncio.run(GenerativeUITool(str(tmp_path), unattended=True).execute(sink=EventSink(), args=form()))


def panel():
    return {"title": "Tuner", "submit_label": "Apply", "blocks": [
        {"type": "stat", "label": "Cost", "value": "${{replicas * 38}}", "delta": "+4", "tone": "success"},
        {"type": "meter", "label": "Exposure", "value": "{{canary}}", "unit": "%",
         "tone": "{{canary > 50 ? 'danger' : 'info'}}"},
        {"type": "sparkline", "label": "p95", "values": [1, 3, 2], "tone": "#ff6ac1"},
        {"type": "badge", "text": "beta"}, {"type": "text", "content": "hi"}, {"type": "divider"},
        {"type": "steps", "items": [{"label": "Plan", "status": "done"}, {"label": "Ship"}]},
    ], "fields": [
        {"id": "replicas", "label": "Replicas", "type": "slider", "min": 1, "max": 16, "step": 1,
         "default": 4, "unit": "pods", "tone": "primary"},
        {"id": "canary", "label": "Canary", "type": "number"},
        {"id": "region", "label": "Region", "type": "segmented",
         "options": [{"label": "US", "value": "us"}, {"label": "EU", "value": "eu"}]},
        {"id": "stars", "label": "Confidence", "type": "rating", "max": 5},
    ]}


def test_panel_blocks_and_new_fields_round_trip():
    form = GenerativeUIArgs.model_validate(panel())
    dumped = form.model_dump()
    assert [block["type"] for block in dumped["blocks"]] == ["stat", "meter", "sparkline", "badge", "text", "divider", "steps"]
    assert dumped["blocks"][6]["items"][1]["status"] == "pending"
    assert dumped["fields"][3]["max"] == 5
    assert validate_submission(form, json.dumps({"replicas": 5, "canary": 30, "region": "eu", "stars": 4})) == {
        "replicas": 5, "canary": 30, "region": "eu", "stars": 4}
    for bad in ({"stars": 6}, {"stars": 4.0}, {"stars": True}, {"region": "asia"}):
        with pytest.raises(ValueError):
            validate_submission(form, json.dumps({"replicas": 5, "canary": 30, "region": "eu", "stars": 4} | bad))


@pytest.mark.parametrize("change", [
    lambda data: data["blocks"][0].update(tone="red"),
    lambda data: data["blocks"][0].update(type="script"),
    lambda data: data["blocks"][1].update(min=10, max=5),
    lambda data: data["blocks"][2].update(values=[1]),
    lambda data: data["blocks"][3].update(text="\x1b]52;c;x\x07"),
    lambda data: data["fields"][3].update(max=11),
    lambda data: data["fields"][3].update(default=0),
    lambda data: data["fields"][3].update(step=1),
    lambda data: data["fields"][2].update(unit="x"),
    lambda data: data["fields"][2].update(options=[]),
    lambda data: data.update(blocks=[{"type": "badge", "text": "x"}] * 25),
])
def test_panel_rejects_bad_specs(change):
    data = panel()
    change(data)
    with pytest.raises(ValidationError):
        GenerativeUIArgs.model_validate(data)
