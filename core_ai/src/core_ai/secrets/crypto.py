"""Authenticated envelope encryption for Symphony credential values and JSON files.

Uses Python stdlib Encrypt-then-MAC (HMAC-SHA256-derived counter stream cipher
plus HMAC-SHA256 authentication over version, nonce, AAD, and ciphertext) so
``symphony-core`` needs no external crypto dependency.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
from pathlib import Path
from typing import Any

from core_ai.secrets.files import atomic_write_private, file_lock
from core_ai.secrets.keychain import get_master_key

_VALUE_PREFIX = "enc:v1:"
_ENVELOPE_VERSION = 1
_ENVELOPE_ALG = "hmac-sha256-ctr"
_NONCE_BYTES = 16
_TAG_BYTES = 32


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
    nonce, sealed = _seal(key, plaintext.encode("utf-8"), aad.encode("utf-8"))
    return f"{_VALUE_PREFIX}{_b64u_encode(nonce + sealed)}"


def decrypt_value(value: str, *, aad: str) -> str:
    if not is_encrypted_value(value):
        return value
    key = _require_key()
    try:
        raw = _b64u_decode(value[len(_VALUE_PREFIX) :])
        if len(raw) <= _NONCE_BYTES + _TAG_BYTES:
            raise ValueError("truncated")
        plaintext = _open(key, raw[:_NONCE_BYTES], raw[_NONCE_BYTES:], aad.encode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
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
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    nonce, sealed = _seal(key, raw, aad.encode("utf-8"))
    return {
        "v": _ENVELOPE_VERSION,
        "enc": _ENVELOPE_ALG,
        "nonce": _b64u_encode(nonce),
        "ciphertext": _b64u_encode(sealed),
    }


def decrypt_json(payload: dict[str, Any], *, aad: str) -> dict[str, Any]:
    if not is_encrypted_json(payload):
        return payload
    key = _require_key()
    try:
        raw = _open(
            key,
            _b64u_decode(payload["nonce"]),
            _b64u_decode(payload["ciphertext"]),
            aad.encode("utf-8"),
        )
        decoded = json.loads(raw.decode("utf-8"))
    except (ValueError, KeyError, UnicodeDecodeError) as exc:
        raise SecretDecryptionError("Failed to decrypt credential file") from exc
    if not isinstance(decoded, dict):
        raise SecretDecryptionError("Decrypted credential payload is not a JSON object")
    return decoded


def encrypt_json_file(path: Path, *, aad: str) -> bool:
    with file_lock(path.with_suffix(".lock")):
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


def _derive_subkeys(master_key: bytes, nonce: bytes) -> tuple[bytes, bytes]:
    enc_key = hmac.new(master_key, b"enc\x00" + nonce, hashlib.sha256).digest()
    mac_key = hmac.new(master_key, b"mac\x00" + nonce, hashlib.sha256).digest()
    return enc_key, mac_key


def _xor_keystream(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    out = bytearray(len(data))
    offset = 0
    counter = 0
    while offset < len(data):
        block = hmac.new(enc_key, nonce + struct.pack(">Q", counter), hashlib.sha256).digest()
        chunk = data[offset : offset + len(block)]
        for i, byte in enumerate(chunk):
            out[offset + i] = byte ^ block[i]
        offset += len(chunk)
        counter += 1
    return bytes(out)


def _compute_tag(mac_key: bytes, nonce: bytes, aad: bytes, ciphertext: bytes) -> bytes:
    mac = hmac.new(mac_key, b"v1\x00", hashlib.sha256)
    mac.update(nonce)
    mac.update(struct.pack(">Q", len(aad)))
    mac.update(aad)
    mac.update(ciphertext)
    return mac.digest()


def _seal(master_key: bytes, plaintext: bytes, aad: bytes) -> tuple[bytes, bytes]:
    nonce = secrets.token_bytes(_NONCE_BYTES)
    enc_key, mac_key = _derive_subkeys(master_key, nonce)
    ciphertext = _xor_keystream(enc_key, nonce, plaintext)
    tag = _compute_tag(mac_key, nonce, aad, ciphertext)
    return nonce, ciphertext + tag


def _open(master_key: bytes, nonce: bytes, sealed: bytes, aad: bytes) -> bytes:
    if len(nonce) != _NONCE_BYTES or len(sealed) < _TAG_BYTES:
        raise ValueError("malformed ciphertext")
    ciphertext, tag = sealed[:-_TAG_BYTES], sealed[-_TAG_BYTES:]
    enc_key, mac_key = _derive_subkeys(master_key, nonce)
    expected = _compute_tag(mac_key, nonce, aad, ciphertext)
    if not hmac.compare_digest(tag, expected):
        raise ValueError("authentication tag mismatch")
    return _xor_keystream(enc_key, nonce, ciphertext)


def _require_key() -> bytes:
    key = get_master_key(create=False)
    if key is None:
        raise SecretDecryptionError("OS keychain master key is unavailable")
    return key


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode((text + "=" * (-len(text) % 4)).encode("ascii"))
