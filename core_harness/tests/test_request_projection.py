import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest

from core_ai.providers.http import RequestTooLargeError
from core_ai.types import Message, StreamEvent
from core_harness.harness import _Run
from core_harness.request_projection import project_images, reduce_request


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
