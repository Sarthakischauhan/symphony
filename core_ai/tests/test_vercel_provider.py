from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from core_ai.models import ModelInfo, ModelPrice, get_model, register_model, unregister_model
from core_ai.models.pricing import turn_cost
from core_ai.providers.credentials import (
    configured_provider_ids,
    find_provider,
    get_provider,
    provider_api_key,
)
from core_ai.providers.factory import build_default_registry
from core_ai.providers.listing import ListedModel
from core_ai.providers.model_ids import default_model_id
from core_ai.providers.vercel import (
    VERCEL_DEFAULT_BASE_URL,
    VERCEL_DEFAULT_GATEWAY_BASE_URL,
    VercelProvider,
    discover_vercel_models,
    evaluation_model_url,
    is_evaluation_model,
    vercel_chat_base_url,
    vercel_gateway_base_url,
    vercel_model_ids,
)
from core_ai.types import Message, StreamEvent


def test_vercel_chat_base_url_normalizes() -> None:
    assert vercel_chat_base_url("") == VERCEL_DEFAULT_BASE_URL
    assert vercel_chat_base_url("https://ai-gateway.vercel.sh") == VERCEL_DEFAULT_BASE_URL
    assert vercel_chat_base_url("https://ai-gateway.vercel.sh/v1") == VERCEL_DEFAULT_BASE_URL


def test_vercel_gateway_base_url_uses_protocol_path() -> None:
    assert vercel_gateway_base_url("") == VERCEL_DEFAULT_GATEWAY_BASE_URL
    assert vercel_gateway_base_url("https://ai-gateway.vercel.sh") == VERCEL_DEFAULT_GATEWAY_BASE_URL
    assert vercel_gateway_base_url("https://ai-gateway.vercel.sh/v1") == VERCEL_DEFAULT_GATEWAY_BASE_URL
    assert vercel_gateway_base_url(VERCEL_DEFAULT_GATEWAY_BASE_URL) == VERCEL_DEFAULT_GATEWAY_BASE_URL
    assert vercel_gateway_base_url("https://gateway.example/v1") == "https://gateway.example/v4/ai"
    assert evaluation_model_url() == f"{VERCEL_DEFAULT_GATEWAY_BASE_URL}/evaluation-model"


def test_vercel_stream_uses_chat_completions() -> None:
    captured: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["payload"] = json.loads(request.content)
        captured["authorization"] = request.headers.get("authorization")
        body = "\n\n".join(
            (
                'data: {"choices":[{"index":0,"delta":{"content":"Hi"}}]}',
                "data: [DONE]",
            )
        )
        return httpx.Response(200, text=body)

    async def collect() -> list[StreamEvent]:
        provider = VercelProvider(
            api_key="gw-key",
            transport=httpx.MockTransport(handler),
        )
        return [
            event
            async for event in provider.stream(
                "anthropic/claude-sonnet-5",
                [Message(role="user", content="Hi")],
                max_output_tokens=128,
                reasoning_effort="high",
            )
        ]

    events = asyncio.run(collect())
    payload = captured["payload"]
    assert captured["path"] == "/v1/chat/completions"
    assert captured["authorization"] == "Bearer gw-key"
    assert payload["model"] == "anthropic/claude-sonnet-5"
    assert payload["stream_options"] == {"include_usage": True}
    assert payload["providerOptions"] == {"gateway": {"caching": "auto"}}
    assert payload["max_tokens"] == 128
    assert "max_completion_tokens" not in payload
    assert payload["reasoning_effort"] == "high"
    assert events[0].delta == "Hi"
    assert events[-1].type == "done"


@pytest.mark.parametrize(("requested", "sent"), [(None, None), ("off", "none"), ("none", "none"), ("low", "low")])
def test_vercel_sends_only_the_requested_effort(requested: str | None, sent: str | None) -> None:
    payload = VercelProvider(api_key="gw-key")._chat_payload(
        "deepseek/deepseek-v4.1-flash-1214",
        [Message(role="user", content="Hi")],
        reasoning_effort=requested,
    )
    assert payload.get("reasoning_effort") == sent


def test_vercel_streams_reasoning_text_and_tokens() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        body = "\n\n".join(
            (
                'data: {"choices":[{"index":0,"delta":{"reasoning":"Check the "}}]}',
                'data: {"choices":[{"index":0,"delta":{"reasoning":"caller."}}]}',
                'data: {"choices":[{"index":0,"delta":{"content":"Done"}}]}',
                'data: {"usage":{"prompt_tokens":10,"completion_tokens":20,'
                '"completion_tokens_details":{"reasoning_tokens":12},"total_tokens":30}}',
                "data: [DONE]",
            )
        )
        return httpx.Response(200, text=body)

    async def collect() -> list[StreamEvent]:
        provider = VercelProvider(api_key="gw-key", transport=httpx.MockTransport(handler))
        return [
            event
            async for event in provider.stream(
                "deepseek/deepseek-v4.1-flash-1214", [Message(role="user", content="Hi")]
            )
        ]

    events = asyncio.run(collect())
    assert [(event.type, event.delta) for event in events if event.delta] == [
        ("reasoning_delta", "Check the "),
        ("reasoning_delta", "caller."),
        ("text_delta", "Done"),
    ]
    assert next(event for event in events if event.type == "usage").reasoning_tokens == 12


def test_discover_vercel_models_lists_price_and_reasoning() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models"
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "openai/gpt-4o"},
                    {
                        "id": "openai/gpt-5.4",
                        "context_window": 1050000,
                        "tags": ["reasoning", "tool-use"],
                        "reasoning_options": [
                            {"type": "toggle"},
                            {"type": "effort", "values": ["none", "low", "medium", "high", "xhigh"]},
                        ],
                        "pricing": {
                            "input": "0.0000025",
                            "output": "0.000015",
                            "input_cache_read": "0.00000025",
                            "input_tiers": [{"cost": "0.000005", "min": 272000}],
                        },
                    },
                    {
                        "id": "anthropic/claude-sonnet-4.5",
                        "tags": ["reasoning"],
                        "reasoning_options": [{"type": "budget_tokens", "min": 1024}],
                        "pricing": {"input": "0.000003", "output": "0.000015"},
                    },
                    {"id": "alibaba/qwen-3-14b", "pricing": {"input": "0", "output": "0"}},
                ]
            },
        )

    names = discover_vercel_models(
        api_key="gw-key",
        transport=httpx.MockTransport(handler),
    )
    by_id = {model.id: model for model in names}
    assert by_id["openai/gpt-4o"] == ListedModel("openai/gpt-4o")
    priced = by_id["openai/gpt-5.4"]
    assert priced.context_limit == 1050000
    assert priced.reasoning is True
    assert dict(priced.thinking_level_map)["off"] == "none"
    assert dict(priced.thinking_level_map)["max"] is None
    assert priced.price == ModelPrice(input=2.5, output=15.0, cache_read=0.25)
    budget = by_id["anthropic/claude-sonnet-4.5"]
    assert budget.reasoning is True and budget.thinking_level_map == ()
    assert budget.price == ModelPrice(input=3.0, output=15.0)
    assert by_id["alibaba/qwen-3-14b"].price == ModelPrice(input=0.0, output=0.0)


def test_vercel_registration_prices_a_turn_and_limits_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    discovered = ListedModel(
        "openai/gpt-5.4",
        context_limit=1050000,
        reasoning=True,
        thinking_level_map=(
            ("off", "none"),
            ("minimal", None),
            ("low", "low"),
            ("medium", "medium"),
            ("high", "high"),
            ("xhigh", "xhigh"),
            ("max", None),
        ),
        price=ModelPrice(input=2.5, output=15.0, cache_read=0.25),
    )
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "gw-key")
    monkeypatch.setattr(
        "core_ai.providers.vercel.discover_vercel_models",
        lambda *args, **kwargs: [discovered],
    )
    try:
        build_default_registry()
        model = get_model("vercel", "openai/gpt-5.4")
        assert model is not None
        assert model.price == discovered.price
        assert model.thinking_level_map == discovered.thinking_level_map
        assert turn_cost(
            "vercel:openai/gpt-5.4",
            input_tokens=1_000_000,
            output_tokens=0,
            cache_read_tokens=1_000_000,
        ) == 0.25
        provider = VercelProvider(api_key="gw-key")
        sent = provider._chat_payload(
            "openai/gpt-5.4",
            [Message(role="user", content="Hi")],
            reasoning_effort="max",
        )
        assert "reasoning_effort" not in sent
        kept = provider._chat_payload(
            "openai/gpt-5.4",
            [Message(role="user", content="Hi")],
            reasoning_effort="high",
        )
        assert kept["reasoning_effort"] == "high"
    finally:
        unregister_model("vercel", "openai/gpt-4o")
        unregister_model("vercel", "openai/gpt-5.4")


def test_vercel_effort_passes_through_before_discovery() -> None:
    register_model(ModelInfo(id="openai/gpt-5.4", provider="vercel", api="chat_completions"))
    try:
        payload = VercelProvider(api_key="gw-key")._chat_payload(
            "openai/gpt-5.4",
            [Message(role="user", content="Hi")],
            reasoning_effort="max",
        )
        assert payload["reasoning_effort"] == "max"
    finally:
        unregister_model("vercel", "openai/gpt-5.4")


def test_vercel_model_ids_keeps_evaluation_models() -> None:
    names = vercel_model_ids(
        {
            "data": [
                {"id": "openai/gpt-4o", "type": "language"},
                {"id": "typesafe-ai/jev", "type": "evaluation"},
                {"id": "openai/text-embedding-3-small", "type": "embedding"},
            ]
        }
    )
    assert names == ["openai/gpt-4o", "typesafe-ai/jev"]


def test_is_evaluation_model_detects_typesafe_jev() -> None:
    assert is_evaluation_model("typesafe-ai/jev") is True
    assert is_evaluation_model("typesafe-ai/jev-latest") is True
    assert is_evaluation_model("anthropic/claude-sonnet-5") is False


def test_vercel_evaluation_model_uses_evaluation_generation_api() -> None:
    captured: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["path"] = request.url.path
        captured["payload"] = json.loads(request.content)
        captured["headers"] = dict(request.headers)
        return httpx.Response(
            200,
            json={
                "answers": {
                    "response": {"type": "boolean", "probability": 0.91},
                },
                "usage": {"inputTokens": 12, "outputTokens": 3},
            },
        )

    async def collect() -> list[StreamEvent]:
        provider = VercelProvider(
            api_key="gw-key",
            transport=httpx.MockTransport(handler),
        )
        return [
            event
            async for event in provider.stream(
                "typesafe-ai/jev",
                [Message(role="user", content="Should we keep helping?")],
            )
        ]

    events = asyncio.run(collect())
    payload = captured["payload"]
    headers = captured["headers"]
    assert captured["path"] == "/v4/ai/evaluation-model"
    assert captured["url"] == f"{VERCEL_DEFAULT_GATEWAY_BASE_URL}/evaluation-model"
    assert "/v1/" not in str(captured["path"])
    assert payload["state"] == "user: Should we keep helping?"
    assert payload["questions"]["response"]["type"] == "boolean"
    assert "providerOptions" not in payload
    assert headers["ai-model-id"] == "typesafe-ai/jev"
    assert headers["ai-evaluation-model-specification-version"] == "4"
    assert [(event.type, event.delta) for event in events if event.type != "usage"] == [
        ("text_delta", "true"),
        ("done", None),
    ]
    usage = next(event for event in events if event.type == "usage")
    assert usage.prompt_tokens == 12
    assert usage.completion_tokens == 3
    assert usage.total_tokens == 15


def test_vercel_evaluation_model_accepts_explicit_questions() -> None:
    captured: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"answers": {"department": {"type": "choice", "choice": "billing"}}},
        )

    async def collect() -> list[StreamEvent]:
        provider = VercelProvider(
            api_key="gw-key",
            transport=httpx.MockTransport(handler),
        )
        questions = {
            "state": {"message": "I was charged twice."},
            "questions": {
                "department": {
                    "type": "choice",
                    "instructions": "Which team should handle this?",
                    "criteria": {"billing": "Payments", "support": "Other"},
                }
            },
        }
        return [
            event
            async for event in provider.stream(
                "typesafe-ai/jev",
                [Message(role="user", content=json.dumps(questions))],
            )
        ]

    events = asyncio.run(collect())
    payload = captured["payload"]
    assert payload["state"] == {"message": "I was charged twice."}
    assert payload["questions"]["department"]["type"] == "choice"
    assert events[0].delta == "billing"


def test_vercel_evaluation_model_emits_tool_call_for_chosen_tool() -> None:
    captured: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"answers": {"next_action": {"type": "choice", "choice": "search"}}},
        )

    async def collect() -> list[StreamEvent]:
        provider = VercelProvider(
            api_key="gw-key",
            transport=httpx.MockTransport(handler),
        )
        return [
            event
            async for event in provider.stream(
                "typesafe-ai/jev",
                [Message(role="user", content="Find the relevant files.")],
                tools=[{"name": "search", "description": "Search the workspace"}],
            )
        ]

    events = asyncio.run(collect())
    payload = captured["payload"]
    assert payload["questions"]["next_action"]["criteria"]["search"] == (
        "Search the workspace"
    )
    assert [(event.type, event.tool_name, event.delta) for event in events] == [
        ("toolcall_start", "search", None),
        ("toolcall_delta", None, "{}"),
        ("done", None, None),
    ]


def test_vercel_registers_from_ai_gateway_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "gw-key")
    monkeypatch.setenv("VERCEL_MODEL", "openai/gpt-4o")
    monkeypatch.setattr(
        "core_ai.providers.vercel.discover_vercel_models",
        lambda *args, **kwargs: [ListedModel("anthropic/claude-sonnet-5")],
    )
    try:
        assert configured_provider_ids() == ("vercel",)
        registry = build_default_registry()
        assert registry.namespaces() == ("vercel",)
        assert isinstance(registry._providers["vercel"], VercelProvider)
        assert registry._providers["vercel"].base_url == VERCEL_DEFAULT_BASE_URL
        assert get_model("vercel", "openai/gpt-4o") is not None
        assert get_model("vercel", "anthropic/claude-sonnet-5") is not None
        assert default_model_id(registry) == "vercel:openai/gpt-4o"
    finally:
        unregister_model("vercel", "openai/gpt-4o")
        unregister_model("vercel", "anthropic/claude-sonnet-5")


def test_vercel_registers_from_alias_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERCEL_AI_GATEWAY_API_KEY", "alias-key")
    monkeypatch.setattr(
        "core_ai.providers.vercel.discover_vercel_models",
        lambda *args, **kwargs: [],
    )
    try:
        spec = get_provider("vercel")
        assert provider_api_key(spec) == "alias-key"
        registry = build_default_registry()
        assert registry.namespaces() == ("vercel",)
        assert default_model_id(registry) == "vercel:openai/gpt-4o"
    finally:
        unregister_model("vercel", "openai/gpt-4o")


def test_find_provider_matches_vercel() -> None:
    assert find_provider("vercel").id == "vercel"  # type: ignore[union-attr]
    assert find_provider("Vercel").id == "vercel"  # type: ignore[union-attr]
    assert find_provider("ai_gateway").id == "vercel"  # type: ignore[union-attr]
    assert find_provider("AI_GATEWAY_API_KEY").id == "vercel"  # type: ignore[union-attr]
