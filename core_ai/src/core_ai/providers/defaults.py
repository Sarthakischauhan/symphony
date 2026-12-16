from __future__ import annotations

import os
from typing import Optional

from core_ai.models import ModelInfo, list_models, register_model, unregister_model
from core_ai.providers.base import BaseProvider
from core_ai.providers.catalog import (
    PROVIDERS,
    MissingProviderCredentials,
    ProviderSpec,
    provider_api_key,
    provider_auth_preference,
    provider_is_configured,
)
from core_ai.providers.listing import ListedModel, upstream_context_limit
from core_ai.registry import ModelRegistry

DEFAULT_MODELS = {spec.id: spec.default_model for spec in PROVIDERS}
_KNOWN_PROVIDERS = {spec.id for spec in PROVIDERS}


def provider_type(provider_id: str) -> type[BaseProvider]:
    """The provider class for ``provider_id``, importing only that provider's module."""
    match provider_id:
        case "openai":
            from core_ai.providers.openai import OpenAIProvider

            return OpenAIProvider
        case "anthropic":
            from core_ai.providers.anthropic import AnthropicProvider

            return AnthropicProvider
        case "gemini":
            from core_ai.providers.gemini import GeminiProvider

            return GeminiProvider
        case "grok":
            from core_ai.providers.grok import GrokProvider

            return GrokProvider
        case "openrouter":
            from core_ai.providers.openrouter import OpenRouterProvider

            return OpenRouterProvider
        case "vercel":
            from core_ai.providers.vercel import VercelProvider

            return VercelProvider
        case "ollama":
            from core_ai.providers.ollama import OllamaProvider

            return OllamaProvider
        case "local":
            from core_ai.providers.local import LocalProvider

            return LocalProvider
    raise KeyError(provider_id)


_MODEL_ENV = (
    "SYMPHONY_MODEL",
    "OPENAI_MODEL",
    "ANTHROPIC_MODEL",
    "GEMINI_MODEL",
    "GROK_MODEL",
    "XAI_MODEL",
    "OPENROUTER_MODEL",
    "VERCEL_MODEL",
    "AI_GATEWAY_MODEL",
    "OLLAMA_MODEL",
    "LOCAL_MODEL",
)


def build_default_registry(
    *,
    openai_api_key: Optional[str] = None,
    anthropic_api_key: Optional[str] = None,
    gemini_api_key: Optional[str] = None,
    grok_api_key: Optional[str] = None,
    openrouter_api_key: Optional[str] = None,
    vercel_api_key: Optional[str] = None,
    ollama_api_key: Optional[str] = None,
    local_api_key: Optional[str] = None,
    openai_base_url: Optional[str] = None,
    anthropic_base_url: Optional[str] = None,
    gemini_base_url: Optional[str] = None,
    grok_base_url: Optional[str] = None,
    openrouter_base_url: Optional[str] = None,
    vercel_base_url: Optional[str] = None,
    ollama_base_url: Optional[str] = None,
    local_base_url: Optional[str] = None,
) -> ModelRegistry:
    """Register every provider that has credentials in the environment."""
    explicit_keys = {
        "openai": openai_api_key,
        "anthropic": anthropic_api_key,
        "gemini": gemini_api_key,
        "grok": grok_api_key,
        "openrouter": openrouter_api_key,
        "vercel": vercel_api_key,
        "ollama": ollama_api_key,
        "local": local_api_key,
    }
    explicit_base_urls = {
        "openai": openai_base_url,
        "anthropic": anthropic_base_url,
        "gemini": gemini_base_url,
        "grok": grok_base_url,
        "openrouter": openrouter_base_url,
        "vercel": vercel_base_url,
        "ollama": ollama_base_url,
        "local": local_base_url,
    }
    registry = ModelRegistry()
    for spec in PROVIDERS:
        env_api_key = provider_api_key(spec)
        explicit_key = explicit_keys[spec.id]
        api_key = explicit_key if explicit_key is not None else env_api_key
        explicit_url = explicit_base_urls[spec.id]
        oauth = None
        if spec.supports_oauth and (
            provider_auth_preference(spec) == "oauth"
            or (not api_key and provider_auth_preference(spec) != "key")
        ):
            from core_ai.oauth import oauth_runtime_for

            oauth = oauth_runtime_for(spec.id)
            if oauth is not None:
                api_key = oauth.api_key
        opted_in = (
            explicit_keys[spec.id] is not None
            or explicit_url is not None
            or provider_is_configured(spec)
        )
        if spec.requires_key:
            if not api_key:
                continue
        elif not opted_in:
            continue
        if not api_key:
            api_key = spec.default_api_key
        base_url = _resolve_base_url(spec, explicit_url)
        if (
            oauth is not None
            and oauth.base_url
            and explicit_url is None
            and not _env_base_url(spec)
        ):
            base_url = oauth.base_url
        if not spec.requires_key and not base_url:
            continue
        kwargs: dict = {"api_key": api_key, "base_url": base_url}
        if oauth is not None:
            kwargs["extra_headers"] = oauth.extra_headers
            kwargs["credential_refresher"] = _oauth_refresher(spec.id)
            if spec.id == "anthropic":
                kwargs["use_bearer"] = True
        registry.register(
            spec.id,
            provider_type(spec.id)(**kwargs),
        )
        _refresh_runtime_models(spec, base_url, api_key)
    if not registry.namespaces():
        raise MissingProviderCredentials()
    return registry


def latest_model_id(registry: ModelRegistry) -> str:
    """The newest general chat model from the first configured direct provider."""
    for provider in registry.namespaces():
        if provider not in {"openai", "anthropic", "gemini", "grok"}:
            continue
        models = [
            model for model in list_models(provider)
            if model.api != "responses" or not model.id.startswith("gpt-image-")
        ]
        dated = [model for model in models if model.release_date]
        if dated:
            return max(dated, key=lambda model: (model.release_date, model.id)).full_id
        if models:
            return models[-1].full_id
    return default_model_id(registry)


def default_model_id(registry: ModelRegistry, model_id: Optional[str] = None, *, follow_latest: bool = False) -> str:
    """Resolve a `provider:model` id from an explicit value, env, or first provider."""
    selected = model_id
    # A saved last_model is an explicit user choice. Environment defaults only
    # fill the gap when no model has been saved.
    if selected and ":" in selected and not follow_latest:
        return _qualified_model_id(selected, registry.namespaces())
    if not selected:
        for name in _MODEL_ENV:
            value = os.getenv(name)
            if not value:
                continue
            provider_name = name.removesuffix("_MODEL").lower()
            provider_name = {"xai": "grok", "ai_gateway": "vercel"}.get(provider_name, provider_name)
            if provider_name in {"local", "ollama"} and ":" not in value:
                continue
            if provider_name in {"openrouter", "vercel"} and ":" not in value:
                value = f"{provider_name}:{value}"
            selected = value
            break
    namespaces = registry.namespaces()
    if selected:
        return _qualified_model_id(selected, namespaces)
    for provider, full_id in DEFAULT_MODELS.items():
        if provider not in namespaces:
            continue
        if follow_latest and provider in {"openai", "anthropic", "gemini", "grok"}:
            return latest_model_id(registry)
        runtime = list_models(provider)
        if provider in {"openrouter", "vercel", "ollama", "local"} and runtime:
            return runtime[0].full_id
        return full_id
    raise RuntimeError("No model providers are registered")


def _oauth_refresher(provider_id: str):
    def refresh(_provider: object) -> dict | None:
        from core_ai.oauth import refresh_oauth_credentials

        return refresh_oauth_credentials(provider_id)

    return refresh


def _env_base_url(spec: ProviderSpec) -> str:
    if not spec.base_url_env:
        return ""
    return (os.getenv(spec.base_url_env) or "").strip()


def _resolve_base_url(spec: ProviderSpec, explicit: Optional[str]) -> str:
    if explicit is not None:
        raw = explicit
    else:
        raw = os.getenv(spec.base_url_env, "") if spec.base_url_env else ""
        if not raw and spec.host_env:
            raw = os.getenv(spec.host_env, "")
        if not raw:
            raw = spec.default_base_url
    if spec.id == "ollama":
        from core_ai.providers.ollama import ollama_chat_base_url

        return ollama_chat_base_url(raw)
    if spec.id == "local":
        from core_ai.providers.local import local_chat_base_url

        return local_chat_base_url(raw)
    if spec.id == "openrouter":
        from core_ai.providers.openrouter import openrouter_chat_base_url

        return openrouter_chat_base_url(raw)
    if spec.id == "vercel":
        from core_ai.providers.vercel import vercel_chat_base_url

        return vercel_chat_base_url(raw)
    return raw


def _refresh_runtime_models(spec: ProviderSpec, base_url: str, api_key: str) -> None:
    if spec.id == "ollama":
        from core_ai.providers.ollama import discover_ollama_models

        discovered = [ListedModel(model_id) for model_id in discover_ollama_models(base_url)]
        preferred = _unqualified_model(os.getenv("OLLAMA_MODEL"))
        _replace_runtime_models(spec.id, _merge_models(preferred, discovered))
        return
    if spec.id == "local":
        from core_ai.providers.local import discover_local_models

        discovered = [ListedModel(model_id) for model_id in discover_local_models(base_url, api_key=api_key)]
        preferred = _unqualified_model(os.getenv("LOCAL_MODEL"))
        _replace_runtime_models(spec.id, _merge_models(preferred, discovered))
        return
    if spec.id == "openrouter":
        from core_ai.providers.openrouter import discover_openrouter_models

        discovered = discover_openrouter_models(base_url, api_key=api_key)
        preferred = _unqualified_model(os.getenv("OPENROUTER_MODEL")) or "openai/gpt-4o"
        _replace_runtime_models(spec.id, _merge_models(preferred, discovered))
        return
    if spec.id == "vercel":
        from core_ai.providers.vercel import discover_vercel_models

        discovered = discover_vercel_models(base_url, api_key=api_key)
        preferred = (
            _unqualified_model(os.getenv("VERCEL_MODEL"))
            or _unqualified_model(os.getenv("AI_GATEWAY_MODEL"))
            or "openai/gpt-4o"
        )
        _replace_runtime_models(spec.id, _merge_models(preferred, discovered))


def _replace_runtime_models(provider: str, models: list[ListedModel]) -> None:
    """Register what a runtime provider serves, each with a context window when one is known.

    The window is the one the provider's own listing reports; failing that,
    the catalog window of the model a routed ``creator/model`` id names.
    """
    for existing in list_models(provider):
        unregister_model(provider, existing.id)
    for model in models:
        register_model(
            ModelInfo(
                id=model.id,
                provider=provider,
                api="chat_completions",
                context_limit=model.context_limit or upstream_context_limit(model.id),
            )
        )


def _merge_models(preferred: str, discovered: list[ListedModel]) -> list[ListedModel]:
    """``preferred`` first (with its listed window when listed), then the rest of the listing."""
    listed = {model.id: model for model in discovered}
    models: list[ListedModel] = []
    if preferred:
        models.append(listed.get(preferred, ListedModel(preferred)))
    models.extend(model for model in discovered if model.id != preferred)
    return models


def _split_known_provider(value: str) -> tuple[str | None, str]:
    """Split `provider:model` only when the left side is a catalog namespace.

    Ollama tags like `qwen2.5-coder:7b` contain a colon but are not
    `provider:model` ids, so they stay intact.
    """
    raw = value.strip()
    provider, separator, model = raw.partition(":")
    if separator and provider in _KNOWN_PROVIDERS and model:
        return provider, model
    return None, raw


def _unqualified_model(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    _provider, model = _split_known_provider(raw)
    return model


def _qualified_model_id(value: str, namespaces: tuple[str, ...]) -> str:
    provider, model = _split_known_provider(value)
    if provider is not None:
        return f"{provider}:{model}"
    fallback = (
        "openai" if "openai" in namespaces
        else namespaces[0] if namespaces
        else "openai"
    )
    return f"{fallback}:{model}"
