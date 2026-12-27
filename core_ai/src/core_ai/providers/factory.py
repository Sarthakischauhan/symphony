from __future__ import annotations

import os
from typing import Optional

from core_ai.providers.base import BaseProvider
from core_ai.providers.credentials import (
    provider_api_key,
    provider_auth_preference,
    provider_is_configured,
)
from core_ai.providers.runtime_models import _refresh_runtime_models
from core_ai.providers.spec import PROVIDERS, MissingProviderCredentials, ProviderSpec
from core_ai.registry import ModelRegistry


def provider_type(provider_id: str) -> type[BaseProvider]:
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
        _register_provider(registry, spec, explicit_keys[spec.id], explicit_base_urls[spec.id])
    if not registry.namespaces():
        raise MissingProviderCredentials()
    return registry


def _register_provider(
    registry: ModelRegistry,
    spec: ProviderSpec,
    explicit_key: Optional[str],
    explicit_url: Optional[str],
) -> None:
    env_api_key = provider_api_key(spec)
    api_key = explicit_key if explicit_key is not None else env_api_key
    oauth = _resolve_oauth(spec, api_key)
    if oauth is not None:
        api_key = oauth.api_key
    opted_in = explicit_key is not None or explicit_url is not None or provider_is_configured(spec)
    if spec.requires_key:
        if not api_key:
            return
    elif not opted_in:
        return
    if not api_key:
        api_key = spec.default_api_key
    base_url = _resolve_base_url(spec, explicit_url)
    if oauth is not None and oauth.base_url and explicit_url is None and not _env_base_url(spec):
        base_url = oauth.base_url
    if not spec.requires_key and not base_url:
        return
    kwargs: dict = {"api_key": api_key, "base_url": base_url}
    if oauth is not None:
        kwargs["extra_headers"] = oauth.extra_headers
        kwargs["credential_refresher"] = _oauth_refresher(spec.id, account_id=oauth.token.account_id)
        if spec.id == "anthropic":
            kwargs["use_bearer"] = True
    registry.register(spec.id, provider_type(spec.id)(**kwargs))
    _refresh_runtime_models(spec, base_url, api_key)


def _resolve_oauth(spec: ProviderSpec, api_key: str) -> object | None:
    if not spec.supports_oauth:
        return None
    preference = provider_auth_preference(spec)
    if preference == "oauth" or (not api_key and preference != "key"):
        from core_ai.oauth import oauth_runtime_for

        return oauth_runtime_for(spec.id)
    return None


def _oauth_refresher(provider_id: str, *, account_id: str = ""):
    def refresh(provider: object) -> dict | None:
        from core_ai.oauth import refresh_oauth_credentials

        current = vars(provider).get("api_key") if isinstance(vars(provider), dict) else None
        current_token = current if isinstance(current, str) and current else None
        return refresh_oauth_credentials(
            provider_id,
            current_access_token=current_token,
            expected_account_id=account_id or None,
        )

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
