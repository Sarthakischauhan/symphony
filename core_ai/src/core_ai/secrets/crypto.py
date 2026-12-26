"""AES-256-GCM envelope encryption for Symphony credential values and JSON files."""

from __future__ import annotations

import base64
import json
import secrets
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core_ai.secrets.files import atomic_write_private
from core_ai.secrets.keychain import get_master_key

_VALUE_PREFIX = "enc:v1:"
_ENVELOPE_VERSION = 1
_ENVELOPE_ALG = "aes-256-gcm"
_NONCE_BYTES = 12


class SecretDecryptionError(RuntimeError):
    pass


def is_encrypted_value(value: str) -> bool:
    return value.startswith(_VALUE_PREFIX)


def encrypt_value(plaintext: str, *, aad: str) -> str:
    if not plaintext or is_encrypted_value(plaintext):
        return plaintext
    key = get_master_key(create=True)
    if key is None:
        return plaintext
    nonce = secrets.token_bytes(_NONCE_BYTES)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
    return f"{_VALUE_PREFIX}{_b64u_encode(nonce + ciphertext)}"


def decrypt_value(value: str, *, aad: str) -> str:
    if not is_encrypted_value(value):
        return value
    key = _require_key()
    try:
        raw = _b64u_decode(value[len(_VALUE_PREFIX) :])
        if len(raw) <= _NONCE_BYTES:
            raise ValueError("truncated")
        plaintext = AESGCM(key).decrypt(raw[:_NONCE_BYTES], raw[_NONCE_BYTES:], aad.encode("utf-8"))
    except (InvalidTag, ValueError) as exc:
        raise SecretDecryptionError("Failed to decrypt credential value") from exc
    return plaintext.decode("utf-8")


def is_encrypted_json(payload: object) -> bool:
    return (
        isinstance(payload, dict)
        and payload.get("v") == _ENVELOPE_VERSION
        and payload.get("enc") == _ENVELOPE_ALG
        and isinstance(payload.get("nonce"), str)
        and isinstance(payload.get("ciphertext"), str)
    )


def encrypt_json(payload: dict[str, Any], *, aad: str) -> dict[str, Any]:
    key = get_master_key(create=True)
    if key is None:
        return payload
    nonce = secrets.token_bytes(_NONCE_BYTES)
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ciphertext = AESGCM(key).encrypt(nonce, raw, aad.encode("utf-8"))
    return {
        "v": _ENVELOPE_VERSION,
        "enc": _ENVELOPE_ALG,
        "nonce": _b64u_encode(nonce),
        "ciphertext": _b64u_encode(ciphertext),
    }


def decrypt_json(payload: dict[str, Any], *, aad: str) -> dict[str, Any]:
    if not is_encrypted_json(payload):
        return payload
    key = _require_key()
    try:
        raw = AESGCM(key).decrypt(
            _b64u_decode(payload["nonce"]),
            _b64u_decode(payload["ciphertext"]),
            aad.encode("utf-8"),
        )
        decoded = json.loads(raw.decode("utf-8"))
    except (InvalidTag, ValueError, KeyError) as exc:
        raise SecretDecryptionError("Failed to decrypt credential file") from exc
    if not isinstance(decoded, dict):
        raise SecretDecryptionError("Decrypted credential payload is not a JSON object")
    return decoded


def encrypt_json_file(path: Path, *, aad: str) -> bool:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(raw, dict) or is_encrypted_json(raw):
        return False
    stored = encrypt_json(raw, aad=aad)
    if not is_encrypted_json(stored):
        return False
    atomic_write_private(path, json.dumps(stored, indent=2) + "\n")
    return True


def _require_key() -> bytes:
    key = get_master_key(create=False)
    if key is None:
        raise SecretDecryptionError("OS keychain master key is unavailable")
    return key


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode((text + "=" * (-len(text) % 4)).encode("ascii"))
