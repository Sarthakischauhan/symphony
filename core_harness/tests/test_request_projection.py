import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest
from core_ai.providers.http import RequestTooLargeError
from core_ai.types import Message, StreamEvent
from core_harness.context import COMPACTED_CONTEXT_MARK
from core_harness.loop import _Run
from core_harness.request_projection import project_images, reduce_request

OMITTED = "[Earlier context omitted due to request size.]"


def oversized():
    return RequestTooLargeError(httpx.Response(413, request=httpx.Request("POST", "https://example.com")))


def image(data):
    return {"type": "image", "data": data, "media_type": "image/png"}


def test_image_budget_protects_latest_user_and_tool_batch():
    messages = [Message(role="user", content=[image("aaaa")]),
                Message(role="user", content=[image("bbbb")]),
                Message(role="tool", tool_call_id="x", content=[image("cccc")])]
    projected = project_images(messages, 1)
    assert projected[0].content[0]["type"] == "text"
    assert projected[1:] == messages[1:]
    assert messages[0].content[0]["type"] == "image"
    assert reduce_request(projected) is None


def test_the_start_of_the_prompt_stays_put_while_images_are_trimmed():
    def sent(count):
        shots = [Message(role="tool", tool_call_id=str(i), content=[image("A" * 40)]) for i in range(count)]
        talk = [part for shot in shots for part in (Message(role="assistant", content="look"), shot)]
        return project_images([Message(role="user", content="go"), *talk], 300)

    def same_start(one, two):
        return two[: len(one)] == one

    held = [same_start(sent(n), sent(n + 1)) for n in range(1, 41)]
    assert held.count(False) <= 7
    assert all(sum(isinstance(part, dict) and part["type"] == "image" for m in sent(n) if isinstance(m.content, list)
                   for part in m.content) * 30 <= 300 for n in range(1, 41))


def test_reduce_request_drops_one_old_exchange_then_shrinks_text():
    old = [
        Message(role="user", content="first"),
        Message(role="assistant", content="answer"),
        Message(role="user", content="second"),
        Message(role="tool", tool_call_id="x", content="y" * 3000),
    ]
    reduced = reduce_request(old)
    assert reduced is not None
    assert [message.content for message in reduced[:3]] == ["first", OMITTED, "second"]
    assert old[0].content == "first"
    again = reduce_request(reduced)
    assert again is not None
    assert len(again[-1].content) < len(reduced[-1].content)
    assert reduced[-1].content == "y" * 3000


def test_reduce_request_keeps_the_system_prompt_the_task_and_the_summary():
    summary = f"{COMPACTED_CONTEXT_MARK}\nearlier work"
    messages = [Message(role="system", content="rules"), Message(role="user", content="task"),
                Message(role="user", content=summary),
                Message(role="assistant", content="a"), Message(role="user", content="steer one"),
                Message(role="assistant", content="b"), Message(role="user", content="steer two"),
                Message(role="assistant", content="c")]

    once = reduce_request(messages)
    assert [m.content for m in once] == ["rules", "task", summary, OMITTED, "steer one", "b", "steer two", "c"]
    twice = reduce_request(once)
    assert [m.content for m in twice] == ["rules", "task", summary, OMITTED, "steer two", "c"]
    assert reduce_request(twice) is None


def test_payload_too_large_400_retries_like_413():
    async def run():
        events, requests = [], []

        async def emit(name, payload):
            events.append((name, payload))

        runner = _Run(SimpleNamespace(emit=emit, model_id="test", limits=SimpleNamespace(max_runtime_seconds=None)), "session")

        async def provider(request):
            requests.append(request)
            if len(requests) == 1:
                response = httpx.Response(400, text="prompt is too long", request=httpx.Request("POST", "https://example.com"))
                raise RequestTooLargeError(response)
            yield StreamEvent(type="usage", prompt_tokens=9, completion_tokens=1, total_tokens=10)

        runner.provider_events = provider
        messages = [
            Message(role="user", content="first"),
            Message(role="assistant", content="old"),
            Message(role="user", content="second"),
        ]
        streamed, projected = await runner.stream(messages, 0, time.monotonic())
        assert streamed.budget_tokens == 9
        assert [message.content for message in projected] == ["first", OMITTED, "second"]
        assert messages[0].content == "first"
        assert any(payload.get("reason") == "request_too_large" for name, payload in events if name == "model_retry_scheduled")
        return len(requests)

    assert asyncio.run(run()) == 2


def test_retry_bounded_before_events_and_preserves_usage():
    async def run(after_event=False, always_fail=False):
        events, requests = [], []
        async def emit(name, payload):
            events.append((name, payload))
        harness = SimpleNamespace(emit=emit, model_id="test", limits=SimpleNamespace(max_runtime_seconds=None))
        runner = _Run(harness, "session")
        async def provider(request):
            requests.append(request)
            if len(requests) == 1 or always_fail:
                if after_event:
                    yield StreamEvent(type="text_delta", delta="hello")
                raise oversized()
            yield StreamEvent(type="usage", prompt_tokens=123, completion_tokens=1, total_tokens=124)
        runner.provider_events = provider
        messages = [Message(role="user", content="hi"), Message(role="tool", tool_call_id="x", content="x" * 100000)]
        if after_event or always_fail:
            with pytest.raises(RequestTooLargeError):
                await runner.stream(messages, 0, time.monotonic())
        else:
            streamed, projected = await runner.stream(messages, 0, time.monotonic())
            assert streamed.budget_tokens == 123
            assert len(projected[-1].content) < len(messages[-1].content)
            assert len(messages[-1].content) == 100000
            assert any(name == "model_retry_scheduled" for name, _ in events)
        return len(requests)
    assert asyncio.run(run()) == 2
    assert asyncio.run(run(after_event=True)) == 1
    assert asyncio.run(run(always_fail=True)) == 4
