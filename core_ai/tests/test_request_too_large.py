import asyncio

import httpx
import pytest

from core_ai.providers.anthropic import AnthropicProvider
from core_ai.providers.gemini import GeminiProvider
from core_ai.providers.http import RequestTooLargeError, is_retryable, payload_too_large, raise_if_request_too_large
from core_ai.providers.openai import OpenAIProvider
from core_ai.types import Message


@pytest.mark.parametrize("provider_class", [OpenAIProvider, AnthropicProvider, GeminiProvider])
def test_stream_413_is_typed_and_not_retried(provider_class):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(413, text="provider potentially verbose details")

    provider = provider_class(api_key="test", transport=httpx.MockTransport(handler))

    async def run():
        return [event async for event in provider.stream("test-model", [Message(role="user", content="hello")])]

    with pytest.raises(RequestTooLargeError) as caught:
        asyncio.run(run())
    assert calls == 1
    assert caught.value.status_code == 413
    assert caught.value.response.status_code == 413
    assert not is_retryable(caught.value)
    assert "too large" in str(caught.value).lower()
    assert "verbose" not in str(caught.value)


@pytest.mark.parametrize("provider_class", [OpenAIProvider, GeminiProvider])
def test_image_generation_413_is_typed(provider_class):
    provider = provider_class(
        api_key="test",
        transport=httpx.MockTransport(lambda request: httpx.Response(413, text="too big")),
    )
    with pytest.raises(RequestTooLargeError) as caught:
        asyncio.run(provider.generate_image("test-model", "hello"))
    assert caught.value.response.status_code == 413


def test_payload_too_large_covers_status_and_body():
    request = httpx.Request("POST", "https://example.com")
    assert payload_too_large(httpx.Response(413, request=request))
    assert payload_too_large(httpx.Response(400, text="The prompt is too long", request=request))
    assert not payload_too_large(httpx.Response(400, text="invalid json", request=request))
    assert not payload_too_large(httpx.Response(429, text="request too large", request=request))
    response = httpx.Response(400, text="context length exceeded", request=request)
    with pytest.raises(RequestTooLargeError):
        raise_if_request_too_large(response)
