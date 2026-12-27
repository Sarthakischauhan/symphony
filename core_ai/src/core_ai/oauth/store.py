from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable, Optional

import httpx

from core_ai.oauth.types import OAuthToken
from core_ai.secrets.crypto import (
    SecretDecryptionError,
    decrypt_json,
    encrypt_json,
    is_encrypted_json,
)
from core_ai.secrets.files import atomic_write_private, file_lock

_OAUTH_AAD_PREFIX = "symphony:oauth:v1:"


def _aad_for(provider_id: str) -> str:
    return f"{_OAUTH_AAD_PREFIX}{provider_id}"


def oauth_dir() -> Path:
    override = os.environ.get("SYMPHONY_HOME", "").strip()
    if override:
        return (Path(override).expanduser() / "oauth").resolve()
    return (Path.home() / ".symphony" / "oauth").expanduser().resolve()


def token_path(provider_id: str) -> Path:
    safe = "".join(ch for ch in provider_id if ch.isalnum() or ch in "-_")
    if not safe or safe != provider_id:
        raise ValueError(f"Invalid provider id: {provider_id}")
    return oauth_dir() / f"{provider_id}.json"


def token_exists(provider_id: str) -> bool:
    try:
        return token_path(provider_id).is_file()
    except ValueError:
        return False


def token_is_encrypted(provider_id: str) -> bool:
    try:
        path = token_path(provider_id)
    except ValueError:
        return False
    if not path.is_file():
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return is_encrypted_json(payload)


def load_token(provider_id: str) -> Optional[OAuthToken]:
    path = token_path(provider_id)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    try:
        payload = decrypt_json(raw, aad=_aad_for(provider_id))
    except SecretDecryptionError:
        return None
    if not isinstance(payload, dict) or not payload.get("access_token"):
        return None
    return OAuthToken.from_json(payload)


def save_token(provider_id: str, token: OAuthToken) -> Path:
    if not token.access_token:
        raise ValueError("OAuth token is missing access_token")
    path = token_path(provider_id)
    stored = encrypt_json(token.to_json(), aad=_aad_for(provider_id))
    payload = json.dumps(stored, indent=2) + "\n"
    atomic_write_private(path, payload)
    return path


def delete_token(provider_id: str) -> None:
    path = token_path(provider_id)
    if path.is_file():
        path.unlink()


def load_valid_token(
    provider_id: str,
    *,
    client: httpx.Client | None = None,
) -> Optional[OAuthToken]:
    token = load_token(provider_id)
    if token is None:
        return None
    if not token.is_expired():
        return token
    if not token.refresh_token:
        return None
    return refresh_and_save_token(
        provider_id,
        expected_access_token=token.access_token,
        require_expired=True,
        client=client,
    )


def refresh_and_save_token(
    provider_id: str,
    *,
    expected_access_token: str | None = None,
    expected_account_id: str | None = None,
    require_expired: bool = False,
    client: httpx.Client | None = None,
    refresher: Callable[..., OAuthToken] | None = None,
) -> Optional[OAuthToken]:
    """Refresh and persist a provider OAuth token under an exclusive file lock.

    Re-reads the token inside the lock (compare-and-set): if another process
    already rotated the token for the same account while we waited for the lock,
    returns the fresh token instead of consuming the rotating refresh token a
    second time. If the disk file now belongs to a different account, refuses
    to adopt or overwrite it.
    """
    refresh_fn = refresh_stored_token if refresher is None else refresher
    lock_path = token_path(provider_id).with_suffix(".lock")
    with file_lock(lock_path):
        current = load_token(provider_id)
        if current is None:
            return None
        if expected_account_id and current.account_id != expected_account_id:
            return None
        if expected_access_token is not None and current.access_token != expected_access_token:
            if not require_expired or not current.is_expired():
                return current
        if require_expired and not current.is_expired():
            return current
        if not current.refresh_token:
            return None
        try:
            refreshed = refresh_fn(provider_id, current, client=client)
        except Exception:
            return None
        if not refreshed.access_token:
            return None
        save_token(provider_id, refreshed)
        return refreshed


def refresh_stored_token(
    provider_id: str,
    token: OAuthToken,
    *,
    client: httpx.Client | None = None,
) -> OAuthToken:
    if provider_id == "openai":
        from core_ai.oauth.openai_codex import refresh_codex_token

        return refresh_codex_token(token, client=client)
    if provider_id == "anthropic":
        from core_ai.oauth.anthropic import refresh_anthropic_token

        return refresh_anthropic_token(token, client=client)
    if provider_id == "grok":
        from core_ai.oauth.xai import refresh_xai_token

        return refresh_xai_token(token, client=client)
    raise ValueError(f"No OAuth refresh for provider: {provider_id}")
