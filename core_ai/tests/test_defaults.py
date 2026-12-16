from __future__ import annotations

import pytest

from core_ai.providers.anthropic import AnthropicProvider
from core_ai.providers.catalog import MissingProviderCredentials, configured_provider_ids, find_provider
from core_ai.providers.defaults import (
    _qualified_model_id,
    _unqualified_model,
    build_default_registry,
    default_model_id,
)
from core_ai.providers.gemini import GeminiProvider
from core_ai.providers.grok import GrokProvider
from core_ai.providers.openai import OpenAIProvider


def test_build_default_registry_registers_available_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")
    monkeypatch.setenv("XAI_API_KEY", "grok-key")

    registry = build_default_registry()

    assert registry.namespaces() == ("openai", "anthropic", "gemini", "grok")
    assert isinstance(registry._providers["openai"], OpenAIProvider)
    assert isinstance(registry._providers["anthropic"], AnthropicProvider)
    assert isinstance(registry._providers["gemini"], GeminiProvider)
    assert isinstance(registry._providers["grok"], GrokProvider)


def test_build_default_registry_requires_at_least_one_key() -> None:
    with pytest.raises(MissingProviderCredentials, match="OPENROUTER_API_KEY"):
        build_default_registry()
    with pytest.raises(RuntimeError, match="AI_GATEWAY_API_KEY"):
        build_default_registry()


def test_saved_model_beats_environment_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")
    monkeypatch.setenv("OPENAI_MODEL", "openai:gpt-5.4")
    registry = build_default_registry()
    assert default_model_id(registry, "gemini:gemini-3.8-flash") == "gemini:gemini-3.8-flash"


def test_default_model_follows_the_newest_release_without_a_user_choice(monkeypatch: pytest.MonkeyPatch) -> None:
    from core_ai.models.types import ModelInfo
    from core_ai.models.registry import register_model

    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    register_model(ModelInfo(id="auto-old", provider="openai", api="responses", release_date="2026-01-01"))
    register_model(ModelInfo(id="auto-new", provider="openai", api="responses", release_date="2026-12-01"))
    registry = build_default_registry()
    assert default_model_id(registry, follow_latest=True) == "openai:auto-new"
    assert default_model_id(registry, "openai:gpt-5.4") == "openai:gpt-5.4"


def test_default_model_id_prefers_first_registered_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")

    registry = build_default_registry()
    assert default_model_id(registry) == "anthropic:claude-sonnet-5"
    assert default_model_id(registry, "claude-opus-5") == "anthropic:claude-opus-5"
    assert default_model_id(registry, "gemini:gemini-3.8-flash") == "gemini:gemini-3.8-flash"


def test_gemini_google_api_key_alias_counts_as_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "google-key")

    assert configured_provider_ids() == ("gemini",)
    registry = build_default_registry()
    assert registry.namespaces() == ("gemini",)


def test_find_provider_matches_id_and_label() -> None:
    assert find_provider("anthropic").id == "anthropic"  # type: ignore[union-attr]
    assert find_provider("OpenAI").id == "openai"  # type: ignore[union-attr]
    assert find_provider("grok").id == "grok"  # type: ignore[union-attr]
    assert find_provider("xai").id == "grok"  # type: ignore[union-attr]
    assert find_provider("openrouter").id == "openrouter"  # type: ignore[union-attr]
    assert find_provider("vercel").id == "vercel"  # type: ignore[union-attr]
    assert find_provider("ai_gateway").id == "vercel"  # type: ignore[union-attr]
    assert find_provider("ollama").id == "ollama"  # type: ignore[union-attr]
    assert find_provider("local").id == "local"  # type: ignore[union-attr]
    assert find_provider("missing") is None


def test_grok_registers_from_xai_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XAI_API_KEY", "xai-key")

    assert configured_provider_ids() == ("grok",)
    registry = build_default_registry()
    assert registry.namespaces() == ("grok",)
    assert isinstance(registry._providers["grok"], GrokProvider)
    assert default_model_id(registry) == "grok:grok-4.7"


def test_unqualified_model_strips_known_provider_prefix_only() -> None:
    assert _unqualified_model("qwen2.5-coder:7b") == "qwen2.5-coder:7b"
    assert _unqualified_model("ollama:qwen2.5-coder:7b") == "qwen2.5-coder:7b"
    assert _unqualified_model("local:llama-3.1-8b") == "llama-3.1-8b"
    assert _unqualified_model("mistral") == "mistral"
    assert _unqualified_model("openai:gpt-5.6-luna") == "gpt-5.6-luna"
    assert _unqualified_model(None) == ""
    assert _unqualified_model("  ") == ""


def test_qualified_model_id_prefixes_unknown_colon_tags() -> None:
    assert _qualified_model_id("qwen2.5-coder:7b", ("ollama",)) == "ollama:qwen2.5-coder:7b"
    assert _qualified_model_id("ollama:qwen2.5-coder:7b", ("ollama",)) == "ollama:qwen2.5-coder:7b"
    assert _qualified_model_id("mistral", ("ollama",)) == "ollama:mistral"
    assert _qualified_model_id("openai:gpt-5.6-luna", ("anthropic",)) == "openai:gpt-5.6-luna"
    assert _qualified_model_id("claude-opus-5", ("anthropic",)) == "anthropic:claude-opus-5"
    assert _qualified_model_id("qwen2.5-coder:7b", ("openai", "ollama")) == (
        "openai:qwen2.5-coder:7b"
    )
