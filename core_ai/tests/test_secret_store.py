"""Tests for keychain-backed credential encryption, private file I/O, and OAuth refresh locking."""

from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path

import httpx
import pytest
from core_ai.oauth.store import (
    load_token,
    load_valid_token,
    refresh_and_save_token,
    save_token,
    token_is_encrypted,
    token_path,
)
from core_ai.oauth.types import OAuthToken
from core_ai.secrets.crypto import (
    SecretDecryptionError,
    decrypt_json,
    decrypt_value,
    encrypt_json,
    encrypt_value,
    is_encrypted_json,
    is_encrypted_value,
)
from core_ai.secrets.files import atomic_write_private
from core_ai.secrets.keychain import (
    KeychainUnavailableError,
    reset_key_cache,
    set_keychain_backend_for_testing,
)


class _MemoryKeychain:
    name = "memory-test-keychain"

    def __init__(self, *, available: bool = True) -> None:
        self._available = available
        self.key: bytes | None = None
        self.set_calls = 0

    def available(self) -> bool:
        return self._available

    def get_key(self) -> bytes | None:
        return self.key

    def set_key(self, key: bytes) -> None:
        self.set_calls += 1
        self.key = key


def _enable_memory_keychain(monkeypatch: pytest.MonkeyPatch, *, available: bool = True) -> _MemoryKeychain:
    backend = _MemoryKeychain(available=available)
    monkeypatch.setenv("SYMPHONY_CREDENTIAL_STORE", "auto")
    set_keychain_backend_for_testing(backend)
    return backend


def test_encrypt_decrypt_value_roundtrip_and_aad_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = _enable_memory_keychain(monkeypatch)
    enc = encrypt_value("sk-secret-123", aad="symphony:env:v1:OPENAI_API_KEY")
    assert is_encrypted_value(enc)
    assert "sk-secret-123" not in enc
    assert backend.set_calls == 1
    assert decrypt_value(enc, aad="symphony:env:v1:OPENAI_API_KEY") == "sk-secret-123"
    with pytest.raises(SecretDecryptionError):
        decrypt_value(enc, aad="symphony:env:v1:ANTHROPIC_API_KEY")
    assert decrypt_value("plain-key", aad="symphony:env:v1:OPENAI_API_KEY") == "plain-key"


def test_encrypt_decrypt_json_roundtrip_and_wrong_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_memory_keychain(monkeypatch)
    payload = {"access_token": "tok-1", "refresh_token": "ref-1"}
    envelope = encrypt_json(payload, aad="symphony:oauth:v1:openai")
    assert is_encrypted_json(envelope)
    assert "tok-1" not in json.dumps(envelope)
    assert decrypt_json(envelope, aad="symphony:oauth:v1:openai") == payload

    _enable_memory_keychain(monkeypatch)
    encrypt_value("init-new-key", aad="symphony:env:v1:INIT")
    with pytest.raises(SecretDecryptionError):
        decrypt_json(envelope, aad="symphony:oauth:v1:openai")


def test_credential_store_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_memory_keychain(monkeypatch, available=False)
    assert encrypt_value("sk-plain", aad="symphony:env:v1:OPENAI_API_KEY") == "sk-plain"

    monkeypatch.setenv("SYMPHONY_CREDENTIAL_STORE", "keyring")
    reset_key_cache()
    with pytest.raises(KeychainUnavailableError):
        encrypt_value("sk-plain", aad="symphony:env:v1:OPENAI_API_KEY")


def test_atomic_write_private_permissions_and_symlink_refusal(tmp_path: Path) -> None:
    target = tmp_path / "private" / "secret.json"
    atomic_write_private(target, '{"ok": true}\n')
    assert target.read_text(encoding="utf-8") == '{"ok": true}\n'
    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
        assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700

    real = tmp_path / "real.txt"
    real.write_text("do not touch", encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    with pytest.raises(OSError, match="symlink"):
        atomic_write_private(link, "pwned")
    assert real.read_text(encoding="utf-8") == "do not touch"


def test_oauth_store_encrypted_roundtrip_and_legacy_plaintext(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_memory_keychain(monkeypatch)
    token = OAuthToken(access_token="access-secret", refresh_token="refresh-secret", account_id="acct_1")
    path = save_token("openai", token)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert is_encrypted_json(raw)
    assert "access-secret" not in path.read_text(encoding="utf-8")
    assert token_is_encrypted("openai") is True

    loaded = load_token("openai")
    assert loaded is not None
    assert loaded.access_token == "access-secret"
    assert loaded.refresh_token == "refresh-secret"

    legacy_path = token_path("anthropic")
    legacy_path.write_text(json.dumps({"access_token": "legacy-tok", "refresh_token": "legacy-ref"}), encoding="utf-8")
    assert token_is_encrypted("anthropic") is False
    legacy = load_token("anthropic")
    assert legacy is not None
    assert legacy.access_token == "legacy-tok"


def test_oauth_refresh_compare_and_set_skips_double_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_memory_keychain(monkeypatch)
    fresh = OAuthToken(
        access_token="already-rotated",
        refresh_token="ref-new",
        expires_at=time.time() + 3600,
        account_id="acct",
    )
    save_token("openai", fresh)

    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(500)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = refresh_and_save_token("openai", expected_access_token="stale-token", client=client)
    assert result is not None
    assert result.access_token == "already-rotated"
    assert called is False
    assert load_valid_token("openai", client=client) is not None
    assert called is False


def test_encrypt_json_file_waits_for_lock_and_preserves_concurrent_rotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    from core_ai.secrets.crypto import encrypt_json_file
    from core_ai.secrets.files import file_lock

    _enable_memory_keychain(monkeypatch)
    path = token_path("openai")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"access_token": "old-plain", "refresh_token": "r1"}), encoding="utf-8")

    started = threading.Event()
    results: list[bool] = []

    def run_migration() -> None:
        started.set()
        results.append(encrypt_json_file(path, aad="symphony:oauth:v1:openai"))

    with file_lock(path.with_suffix(".lock")):
        worker = threading.Thread(target=run_migration)
        worker.start()
        started.wait(timeout=2)
        time.sleep(0.05)
        save_token("openai", OAuthToken(access_token="fresh-rotated", refresh_token="r2"))

    worker.join(timeout=5)
    assert results == [False]
    loaded = load_token("openai")
    assert loaded is not None
    assert loaded.access_token == "fresh-rotated"
