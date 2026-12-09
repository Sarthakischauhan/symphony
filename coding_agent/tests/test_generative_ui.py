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
