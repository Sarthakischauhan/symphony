"""Runs that go on for hours: background work, cut-off replies, outages and full context windows."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from core_ai.providers.http import RequestTooLargeError
from core_ai.types import Message, StreamEvent

from core_harness import (
    Checkpoint,
    CoreHarness,
    EventSink,
    HarnessConfig,
    HarnessLimitExceeded,
    SubagentAddon,
    Tool,
    estimate_prompt_tokens,
    loop,
)

REQUEST = httpx.Request("POST", "https://example.com")


def text(value: str, reason: str = "") -> list[StreamEvent]:
    events = [StreamEvent(type="text_delta", delta=value)] if value else []
    if reason:
        events.append(StreamEvent(type="incomplete", incomplete_reason=reason))
    return [*events, StreamEvent(type="done")]


def call(name: str, **arguments: Any) -> list[StreamEvent]:
    return [StreamEvent(type="toolcall_start", content_index=0, tool_call_id=f"{name}-{arguments}", tool_name=name),
            StreamEvent(type="toolcall_delta", content_index=0, delta=json.dumps(arguments)),
            StreamEvent(type="done")]


class Registry:
    """Plays ``turns`` in order. A turn is events, an exception, or a function of the request."""

    def __init__(self, *turns: Any) -> None:
        self.turns = list(turns)
        self.requests: list[list[Message]] = []

    async def stream(self, model_id, messages, tools=None, **options):
        self.requests.append(list(messages))
        turn = self.turns.pop(0) if len(self.turns) > 1 else self.turns[0]
        turn = turn(messages) if callable(turn) else turn
        if isinstance(turn, Exception):
            raise turn
        for event in turn:
            if isinstance(event, Exception):
                raise event
            yield event


def build(registry: Any, *, tools: Any = None, addons: Any = None, **config: Any) -> CoreHarness:
    return CoreHarness(registry=registry, model_id="fake:m", system_prompt="rules", sink=EventSink(), tools=tools,
                       addons=addons, config=HarnessConfig(**{"max_turns": None, **config}))


def types(harness: CoreHarness) -> list[str]:
    return [event.event_type for event in harness.sink.events]


class ParentAndChild:
    """The parent spawns a child and says so. The child takes a while, then reports."""

    async def stream(self, model_id, messages, tools=None, **options):
        seen = "\n".join(str(message.content) for message in messages)
        if messages[0].content != "rules":
            await asyncio.sleep(0.05)
            events = text("the child result")
        elif "the child result" in seen:
            events = text("Final answer using the child result")
        elif any(message.role == "tool" for message in messages):
            events = text("Started it.")
        else:
            events = call("spawn_agent", prompt="sub task", label="kid")
        for event in events:
            yield event


def test_a_run_that_waits_ends_with_the_childs_result() -> None:
    harness = build(ParentAndChild(), addons=[SubagentAddon(background=True)], wait_for_background=True)

    result = asyncio.run(harness.run("task"))

    assert result.output_text == "Final answer using the child result"
    waiting = [event for event in harness.sink.events if event.event_type == "waiting_for_children"]
    assert [event.payload["child_ids"] for event in waiting] == [list(harness.child_tasks)]
    assert types(harness).count("run_completed") == 2


def test_a_run_returns_at_once_by_default() -> None:
    async def go() -> str:
        harness = build(ParentAndChild(), addons=[SubagentAddon(background=True)])
        result = await harness.run("task")
        await harness.aclose()
        return result.output_text

    assert asyncio.run(go()) == "Started it."


def test_waiting_stops_at_the_runtime_limit() -> None:
    class Slow(ParentAndChild):
        async def stream(self, model_id, messages, tools=None, **options):
            if messages[0].content != "rules":
                await asyncio.sleep(30)
            async for event in super().stream(model_id, messages, tools, **options):
                yield event

    harness = build(Slow(), addons=[SubagentAddon(background=True)], wait_for_background=True, max_runtime_seconds=0.2)

    with pytest.raises(HarnessLimitExceeded, match="max_runtime_seconds"):
        asyncio.run(harness.run("task"))
    assert all(record.task.done() for record in harness.child_tasks.values())


@pytest.mark.parametrize("cut", [text("Fixed 3 of 9. ", "max_output_tokens"), [StreamEvent(type="text_delta", delta="Fixed 3 of 9. ")],
                                 [StreamEvent(type="text_delta", delta="Fixed 3 of 9. "), httpx.ReadError("reset")]])
def test_a_cut_off_reply_is_continued_and_returned_whole(cut: list[Any]) -> None:
    registry = Registry(cut, text("Then the other 6."))
    harness = build(registry, max_reply_continuations=3)

    result = asyncio.run(harness.run("fix the tests"))

    assert (result.output_text, result.stop_reason) == ("Fixed 3 of 9. Then the other 6.", "completed")
    assert [message.role for message in registry.requests[1]] == ["system", "user", "assistant", "user"]
    assert loop.CONTINUE_REPLY in str(registry.requests[1][-1].content)


def test_continuing_can_lead_back_to_work() -> None:
    registry = Registry(text("Next I will", "max_output_tokens"), call("ping"), text("All done."))
    harness = build(registry, tools=[Tool(ping)], max_reply_continuations=3)

    assert asyncio.run(harness.run("go")).output_text == "All done."


def test_a_reply_that_is_always_cut_off_stops_and_says_so() -> None:
    registry = Registry(text("x", "max_output_tokens"))
    harness = build(registry, max_reply_continuations=2)

    result = asyncio.run(harness.run("go"))
    saved: Checkpoint = asyncio.run(harness.persistence.load_checkpoint(session_id=harness.current_session_id))

    assert (len(registry.requests), result.output_text, result.stop_reason) == (3, "xxx", "max_output_tokens")
    assert saved.metadata["stop_reason"] == "max_output_tokens"


@pytest.mark.parametrize("reason", ["refusal", "content_filter"])
def test_a_refusal_is_not_continued(reason: str) -> None:
    registry = Registry(text("No.", reason))

    assert asyncio.run(build(registry, max_reply_continuations=3).run("go")).stop_reason == reason
    assert len(registry.requests) == 1


def test_an_empty_cut_off_reply_leaves_no_empty_message() -> None:
    registry = Registry(text("", "max_output_tokens"), text("ok"))

    asyncio.run(build(registry, max_reply_continuations=1).run("go"))

    assert [message.role for message in registry.requests[1]] == ["system", "user", "user"]


def test_an_outage_is_waited_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loop, "OUTAGE_FIRST_DELAY", 0.01)
    down = httpx.ConnectError("network unreachable")
    registry = Registry(down, down, down, text("back online"))
    harness = build(registry, max_outage_seconds=30)

    assert asyncio.run(harness.run("go")).output_text == "back online"
    retries = [event.payload for event in harness.sink.events if event.event_type == "model_retry_scheduled"]
    assert [(retry["attempt"], retry["reason"], retry["retry_after"]) for retry in retries] == [
        (1, "connection_error", 0.01), (2, "connection_error", 0.02), (3, "connection_error", 0.04)]


@pytest.mark.parametrize(("error", "config", "requests"), [
    (httpx.ConnectError("down"), {}, 1),
    (ValueError("a bug"), {"max_outage_seconds": 30}, 1),
])
def test_other_failures_still_end_the_run(error: Exception, config: dict[str, Any], requests: int) -> None:
    registry = Registry(error)

    with pytest.raises(type(error)):
        asyncio.run(build(registry, **config).run("go"))
    assert len(registry.requests) == requests


def test_an_outage_that_outlasts_the_limit_ends_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loop, "OUTAGE_FIRST_DELAY", 0.02)

    with pytest.raises(httpx.ConnectError):
        asyncio.run(asyncio.wait_for(build(Registry(httpx.ConnectError("down")), max_outage_seconds=0.1).run("go"), 5))


def test_a_fallback_model_is_used_instead_of_waiting() -> None:
    registry = Registry(httpx.ConnectError("down"), text("from the fallback"))
    harness = build(registry, max_outage_seconds=3600, fallback_model_id="fake:other")

    assert asyncio.run(asyncio.wait_for(harness.run("go"), 5)).output_text == "from the fallback"


def ping() -> str:
    return "x" * 4_000


def is_turn(messages: list[Message]) -> bool:
    return messages[-1].role == "tool" or messages[-1].content == "the task"


def limited(window: int, turns: int) -> Any:
    """Calls ``ping`` for ``turns`` turns, and refuses any request over ``window`` tokens."""
    done = 0

    def reply(messages: list[Message]) -> Any:
        nonlocal done
        if estimate_prompt_tokens(messages) > window:
            return RequestTooLargeError(httpx.Response(400, request=REQUEST), context_exceeded=True)
        if not is_turn(messages):
            return text("summary of the work")
        done += 1
        return call("ping") if done <= turns else text("finished")

    return reply


def test_an_unknown_window_is_learned_from_the_first_refusal() -> None:
    registry = Registry(limited(10_000, turns=60))
    harness = build(registry, tools=[Tool(ping)], compaction_keep_recent_tools=2)
    assert harness.state.context_limit("fake:m") is None

    result = asyncio.run(harness.run("the task"))

    turns = [request for request in registry.requests if is_turn(request)]
    refused = [request for request in turns if estimate_prompt_tokens(request) > 10_000]
    assert result.output_text == "finished"
    assert len(refused) == 1 and 9_000 < harness.state.context_limit("fake:m") < 11_000
    assert all(any(message.content == "the task" for message in request) for request in turns)
    assert types(harness).count("compaction_completed") > 1


def test_turning_compaction_off_still_shortens_a_refused_request() -> None:
    registry = Registry(limited(10_000, turns=12))
    harness = build(registry, tools=[Tool(ping)], context_compact_ratio=None)

    assert asyncio.run(harness.run("the task")).output_text == "finished"
    assert "compaction_started" not in types(harness)


def test_too_many_bytes_does_not_teach_a_smaller_window() -> None:
    too_big = RequestTooLargeError(httpx.Response(413, request=REQUEST))
    history = [Message(role="user", content="a"), Message(role="assistant", content="b")]
    harness = build(Registry(too_big, text("ok")))

    assert asyncio.run(harness.run("c", conversation=history)).output_text == "ok"
    assert harness.state.context_limit("fake:m") is None


def test_running_out_of_window_mid_reply_compacts_and_continues() -> None:
    history = [Message(role=role, content="y" * 2_000) for _ in range(20) for role in ("user", "assistant")]
    registry = Registry(text("Part one, ", "context_window_exceeded"),
                        lambda messages: text("summary") if messages[0].content != "rules" else text("part two."),
                        text("part two."))
    harness = build(registry, max_reply_continuations=3, compaction_keep_recent_tools=4,
                    context_limits={"fake:m": 100_000})

    assert asyncio.run(harness.run("go", conversation=history)).output_text == "Part one, part two."
    assert estimate_prompt_tokens(registry.requests[-1]) < estimate_prompt_tokens(registry.requests[0]) / 2
