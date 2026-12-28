from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from core_ai.providers.anthropic import AnthropicProvider
from core_ai.providers.gemini import GeminiProvider
from core_ai.providers.grok import GrokProvider
from core_ai.providers.openai import OpenAIProvider
from core_ai.registry import ModelRegistry
from core_ai.types import Message, ModelSettings

_TOOLS = [{"name": "ping", "description": "p", "parameters": {"type": "object", "properties": {}}}]
_SETTINGS = ModelSettings(temperature=0.2, max_output_tokens=50, tool_choice="ping", cache_ttl="1h",
                          extra_body={"seed": 7})


def _sent(factory, model: str, settings: ModelSettings = _SETTINGS) -> dict:
    requests: list[dict] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, text="", headers={"content-type": "text/event-stream"})

    registry = ModelRegistry()
    registry.register("p", factory("key", transport=httpx.MockTransport(handle)))

    async def run() -> None:
        messages = [Message(role="system", content="s"), Message(role="user", content="go")]
        async for _ in registry.stream(f"p:{model}", messages, _TOOLS, settings=settings):
            pass

    asyncio.run(run())
    return requests[0]


def test_anthropic_request() -> None:
    body = _sent(AnthropicProvider, "m")
    assert (body["temperature"], body["max_tokens"], body["seed"]) == (0.2, 50, 7)
    assert body["tool_choice"] == {"type": "tool", "name": "ping"}
    assert body["tools"][-1]["cache_control"] == body["system"][0]["cache_control"] == {
        "type": "ephemeral", "ttl": "1h"}


@pytest.mark.parametrize(("factory", "model", "choice", "limit"), [
    (OpenAIProvider, "o3-mini", {"type": "function", "function": {"name": "ping"}}, "max_completion_tokens"),
    (GrokProvider, "grok-x", {"type": "function", "function": {"name": "ping"}}, "max_completion_tokens"),
    (OpenAIProvider, "gpt-x", {"type": "function", "name": "ping"}, "max_output_tokens"),
])
def test_openai_shaped_requests(factory, model, choice, limit) -> None:
    body = _sent(factory, model)
    assert (body["temperature"], body[limit], body["seed"], body["tool_choice"]) == (0.2, 50, 7, choice)


def test_gemini_request() -> None:
    body = _sent(GeminiProvider, "m")
    assert body["generationConfig"] == {"maxOutputTokens": 50, "temperature": 0.2}
    assert body["toolConfig"] == {"functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": ["ping"]}}
    assert body["seed"] == 7
