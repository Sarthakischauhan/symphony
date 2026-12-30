import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from coding_agent.web.backend import CodingAgentBackend, LiveSession
from core_server.runs import RunRecord

from core_harness import HarnessResult
from core_server import RunContext, RunRequest


def test_web_recap_after_done_and_superseded_runs(monkeypatch):
    async def exercise():
        order = []
        result = HarnessResult(output_text="done", messages=[])
        agent = SimpleNamespace(
            turn_recap=SimpleNamespace(cancel=Mock(side_effect=lambda: order.append("cancel"))),
            harness=SimpleNamespace(model_id="test"),
            run=AsyncMock(return_value=result),
            schedule_turn_recap=Mock(side_effect=lambda result, idle: order.append(("recap", result, idle))),
        )
        sink = SimpleNamespace(cursor=0, saved=0, stream=SimpleNamespace(trim=Mock()), run=None,
                               end_run=AsyncMock(side_effect=lambda *args: order.append("done")))
        live = LiveSession(SimpleNamespace(session_id="s"), agent, sink, object())
        monkeypatch.setattr("coding_agent.web.backend.session_records", AsyncMock(return_value={"events": []}))
        monkeypatch.setattr("coding_agent.web.backend.commands.slash_command", lambda *args: None)
        backend = object.__new__(CodingAgentBackend)
        request = RunRequest(message="hello")
        await live.run("one", request, [], object())
        assert order == ["cancel"]
        await backend._announce_end(live, RunRecord("one", RunContext("s"), status="completed"))
        assert order[1:3] == ["done", ("recap", result, order[2][2])]
        idle = order[2][2]
        assert idle()
        await live.run("two", request, [], object())
        assert order[3] == "cancel"
        assert not idle()
        await live.run("three", request, [], object())
        await backend._announce_end(live, RunRecord("two", RunContext("s"), status="completed"))
        assert len([event for event in order if isinstance(event, tuple)]) == 1
        await backend._announce_end(live, RunRecord("three", RunContext("s"), status="completed"))
        assert len([event for event in order if isinstance(event, tuple)]) == 2

    asyncio.run(exercise())
