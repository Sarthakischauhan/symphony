from __future__ import annotations

import os
from typing import Mapping, Optional

from core_ai.providers.spec import PROVIDERS, ProviderSpec


def get_provider(provider_id: str) -> ProviderSpec:
    for spec in PROVIDERS:
        if spec.id == provider_id:
            return spec
    raise KeyError(f"Unknown provider: {provider_id}")


def find_provider(value: str) -> Optional[ProviderSpec]:
    needle = value.strip().lower()
    if not needle:
        return None
    matches = [
        spec
        for spec in PROVIDERS
        if needle in _provider_names(spec)
    ]
    return matches[0] if len(matches) == 1 else None


def provider_api_key(
    spec: ProviderSpec,
    environ: Mapping[str, str] | None = None,
) -> Optional[str]:
    env = os.environ if environ is None else environ
    for name in (spec.env_key, *spec.env_aliases):
        value = (env.get(name) or "").strip()
        if value:
            return value
    return None


def provider_has_oauth(spec: ProviderSpec) -> bool:
    if not spec.supports_oauth:
        return False
    from core_ai.oauth.store import load_token

    token = load_token(spec.id)
    return bool(token and token.access_token)


def provider_auth_preference(spec: ProviderSpec) -> str:
    if not spec.supports_oauth:
        return "key"
    value = (os.getenv(f"SYMPHONY_{spec.id.upper()}_AUTH") or "").strip().lower()
    if value in {"key", "oauth"}:
        return value
    from core_ai.oauth.store import load_token

    token = load_token(spec.id)
    token_preference = (token.raw.get("auth") if token is not None else "")
    return token_preference if token_preference in {"key", "oauth"} else "auto"


def provider_is_configured(
    spec: ProviderSpec,
    environ: Mapping[str, str] | None = None,
) -> bool:
    env = os.environ if environ is None else environ
    if spec.requires_key:
        if provider_api_key(spec, env) or provider_has_oauth(spec):
            return True
        return False
    if spec.base_url_env and (env.get(spec.base_url_env) or "").strip():
        return True
    if spec.host_env and (env.get(spec.host_env) or "").strip():
        return True
    if spec.enabled_env and _env_flag(env.get(spec.enabled_env)):
        return True
    if spec.default_base_url and provider_api_key(spec, env):
        return True
    return False


def configured_provider_ids(environ: Mapping[str, str] | None = None) -> tuple[str, ...]:
    return tuple(spec.id for spec in PROVIDERS if provider_is_configured(spec, environ))


def has_configured_provider(environ: Mapping[str, str] | None = None) -> bool:
    return bool(configured_provider_ids(environ))


def _provider_names(spec: ProviderSpec) -> set[str]:
    names = {
        spec.id,
        spec.label.lower(),
        spec.env_key.lower(),
        spec.env_key.lower().removesuffix("_api_key"),
    }
    for alias in spec.env_aliases:
        lowered = alias.lower()
        names.add(lowered)
        names.add(lowered.removesuffix("_api_key"))
    return names


def _env_flag(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}
