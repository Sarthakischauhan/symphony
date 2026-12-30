"""Global `~/.symphony/.env` helpers for provider API keys."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Mapping

from core_ai.providers.credentials import get_provider
from core_ai.providers.spec import PROVIDERS, ProviderSpec
from core_ai.secrets.crypto import (
    SecretDecryptionError,
    decrypt_value,
    encrypt_value,
    is_encrypted_value,
)
from core_ai.secrets.files import atomic_write_private, file_lock
from dotenv import dotenv_values

OFFLINE_HINT = "Agent is offline. Run /login to sign in or add an API key."

_ENV_ASSIGN = re.compile(
    r"^(?P<prefix>\s*(?:export\s+)?)(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?P<eq>\s*=\s*)(?P<value>.*)$"
)
_NEEDS_QUOTES = re.compile(r"""[\s#"\\']""")
_ENV_AAD_PREFIX = "symphony:env:v1:"
_SECRET_SUFFIXES = ("_API_KEY", "_KEY", "_TOKEN", "_SECRET", "_PASSWORD", "_CREDENTIAL")
_PROVIDER_SECRET_NAMES = frozenset(
    name
    for spec in PROVIDERS
    for name in (spec.env_key, *spec.env_aliases)
    if name
)
_LOADED_ENV: dict[str, str] = {}
_LOADED_GLOBAL_SECRETS: dict[str, str] = {}


def _env_aad(name: str) -> str:
    return f"{_ENV_AAD_PREFIX}{name}"


def is_secret_env_name(name: str) -> bool:
    upper = name.upper()
    if upper in _PROVIDER_SECRET_NAMES:
        return True
    return upper.endswith(_SECRET_SUFFIXES)


def global_env_path() -> Path:
    override = os.environ.get("SYMPHONY_HOME", "").strip()
    if override:
        return (Path(override).expanduser() / ".env").resolve()
    return (Path.home() / ".symphony" / ".env").expanduser().resolve()


def workspace_env_path(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve() / ".env"


def load_provider_env(workspace: str | Path, *, reload: bool = False) -> None:
    if reload:
        for name, value in tuple(_LOADED_ENV.items()):
            if os.environ.get(name) == value:
                os.environ.pop(name, None)
            _LOADED_ENV.pop(name, None)
        _LOADED_GLOBAL_SECRETS.clear()
    global_path = global_env_path()
    workspace_path = workspace_env_path(workspace)
    global_entries = _dotenv_entries(global_path, decrypt=True)
    workspace_entries: dict[str, str] = {}
    if workspace_path.resolve() != global_path:
        workspace_entries = _dotenv_entries(workspace_path, decrypt=False)
    merged = {**global_entries, **workspace_entries}
    for name, value in merged.items():
        if name not in os.environ:
            os.environ[name] = value
            _LOADED_ENV[name] = value
            if name in global_entries and name not in workspace_entries and is_secret_env_name(name):
                _LOADED_GLOBAL_SECRETS[name] = value


def scrubbed_subprocess_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a subprocess environment without provider secrets loaded from ``~/.symphony/.env``."""
    env = dict(os.environ if base is None else base)
    for name, value in tuple(_LOADED_GLOBAL_SECRETS.items()):
        if env.get(name) == value:
            env.pop(name, None)
    return env


def save_provider_key(provider_id: str, api_key: str) -> ProviderSpec:
    return save_provider_settings(provider_id, api_key=api_key)


def save_provider_auth(provider_id: str, auth: str) -> None:
    if auth not in {"key", "oauth"}:
        raise ValueError(f"Unknown authentication method: {auth}")
    name = f"SYMPHONY_{provider_id.upper()}_AUTH"
    upsert_dotenv(global_env_path(), {name: auth})
    os.environ[name] = auth


def save_provider_settings(
    provider_id: str,
    *,
    api_key: str = "",
    base_url: str = "",
) -> ProviderSpec:
    spec = get_provider(provider_id)
    key = api_key.strip()
    url = base_url.strip()
    updates: dict[str, str] = {}
    if spec.requires_key:
        if not key:
            raise ValueError(f"{spec.label} API key cannot be empty")
        updates[spec.env_key] = key
    else:
        if key:
            updates[spec.env_key] = key
        resolved_url = url or spec.default_base_url
        if spec.base_url_env:
            if not resolved_url:
                raise ValueError(f"{spec.label} base URL cannot be empty")
            updates[spec.base_url_env] = resolved_url
        elif not key:
            raise ValueError(f"{spec.label} needs a base URL or API key")
    upsert_dotenv(global_env_path(), updates)
    for name, value in updates.items():
        os.environ[name] = value
        _LOADED_ENV[name] = value
        if is_secret_env_name(name):
            _LOADED_GLOBAL_SECRETS[name] = value
    return spec


def upsert_dotenv(
    path: str | Path,
    updates: Mapping[str, str],
    *,
    encrypt_secrets: bool = True,
) -> None:
    path = Path(path)
    lock_path = path.with_name(f"{path.name}.lock")
    with file_lock(lock_path):
        _upsert_dotenv_locked(path, updates, encrypt_secrets=encrypt_secrets)


def _upsert_dotenv_locked(
    path: Path,
    updates: Mapping[str, str],
    *,
    encrypt_secrets: bool = True,
) -> None:
    remaining: dict[str, str] = {}
    for name, value in updates.items():
        if not value:
            continue
        if encrypt_secrets and is_secret_env_name(name):
            remaining[name] = encrypt_value(value, aad=_env_aad(name))
        else:
            remaining[name] = value
    lines: list[str] = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("#"):
                lines.append(line)
                continue
            match = _ENV_ASSIGN.match(line)
            if match and match.group("name") in remaining:
                lines.append(
                    f"{match.group('prefix')}{match.group('name')}"
                    f"{match.group('eq')}{_quote_env(remaining.pop(match.group('name')))}"
                )
            else:
                lines.append(line)
    else:
        lines.extend(["# Symphony provider credentials", ""])
    if remaining:
        if lines and lines[-1] != "":
            lines.append("")
        for name, value in remaining.items():
            lines.append(f"{name}={_quote_env(value)}")
    atomic_write_private(path, "\n".join(lines) + "\n")


def plaintext_global_env_keys() -> list[str]:
    """Return secret-named keys in ``~/.symphony/.env`` that are currently stored in plaintext."""
    path = global_env_path()
    if not path.is_file():
        return []
    found: list[str] = []
    for name, value in dotenv_values(path).items():
        if name and value and is_secret_env_name(name) and not is_encrypted_value(value):
            found.append(name)
    return found


def migrate_global_env_encryption() -> int:
    """Encrypt any plaintext secret values in ``~/.symphony/.env`` in place."""
    path = global_env_path()
    if not path.is_file():
        return 0
    lock_path = path.with_name(f"{path.name}.lock")
    with file_lock(lock_path):
        if not path.is_file():
            return 0
        to_encrypt = {
            name: value
            for name, value in dotenv_values(path).items()
            if name and value and is_secret_env_name(name) and not is_encrypted_value(value)
        }
        if not to_encrypt:
            return 0
        _upsert_dotenv_locked(path, to_encrypt, encrypt_secrets=True)
        return len(to_encrypt)


def _dotenv_entries(path: Path, *, decrypt: bool) -> dict[str, str]:
    if not path.exists():
        return {}
    entries: dict[str, str] = {}
    for name, value in dotenv_values(path).items():
        if not name or value is None:
            continue
        if decrypt and is_encrypted_value(value):
            try:
                value = decrypt_value(value, aad=_env_aad(name))
            except SecretDecryptionError:
                continue
        entries[name] = value
    return entries


def _quote_env(value: str) -> str:
    if _NEEDS_QUOTES.search(value):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value
