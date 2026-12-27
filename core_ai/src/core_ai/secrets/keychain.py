"""OS keychain master-key provider for Symphony credential encryption.

Mode selection via ``SYMPHONY_CREDENTIAL_STORE``:
- ``auto`` (default): use OS keychain when available, fall back to ``0o600`` plaintext.
- ``keyring``: require OS keychain; raise :class:`KeychainUnavailableError` if unavailable.
- ``file``: disable encryption and use ``0o600`` plaintext files only.
"""

from __future__ import annotations

import base64
import os
import secrets
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from core_ai.secrets.files import atomic_write_private, file_lock

KEY_BYTES = 32
_SERVICE = "symphony-credential-key"
_ACCOUNT = "master"
_MODES = frozenset({"auto", "keyring", "file"})

_BACKEND_OVERRIDE: KeychainBackend | None = None
_CACHED_KEY: bytes | None = None
_CACHED_BACKEND: str | None = None
_PROBE_FAILED: bool = False


class KeychainUnavailableError(RuntimeError):
    pass


@dataclass(frozen=True)
class EncryptionStatus:
    mode: str
    backend: str | None
    active: bool


class KeychainBackend(Protocol):
    name: str

    def available(self) -> bool: ...
    def get_key(self) -> bytes | None: ...
    def set_key(self, key: bytes) -> None: ...


def set_keychain_backend_for_testing(backend: KeychainBackend | None) -> None:
    global _BACKEND_OVERRIDE
    _BACKEND_OVERRIDE = backend
    reset_key_cache()


def reset_key_cache() -> None:
    global _CACHED_KEY, _CACHED_BACKEND, _PROBE_FAILED
    _CACHED_KEY = None
    _CACHED_BACKEND = None
    _PROBE_FAILED = False


def credential_store_mode() -> str:
    raw = os.environ.get("SYMPHONY_CREDENTIAL_STORE", "auto").strip().lower()
    return raw if raw in _MODES else "auto"


def encryption_status() -> EncryptionStatus:
    mode = credential_store_mode()
    if mode == "file":
        return EncryptionStatus(mode=mode, backend=None, active=False)
    backend = _select_backend()
    if backend is None or (_PROBE_FAILED and mode == "auto"):
        return EncryptionStatus(mode=mode, backend=None, active=False)
    return EncryptionStatus(mode=mode, backend=_CACHED_BACKEND or backend.name, active=True)


def get_master_key(*, create: bool) -> bytes | None:
    global _CACHED_KEY, _CACHED_BACKEND, _PROBE_FAILED
    mode = credential_store_mode()
    if mode == "file":
        return None
    if _CACHED_KEY is not None:
        return _CACHED_KEY
    if _PROBE_FAILED and mode == "auto":
        return None
    backend = _select_backend()
    if backend is None:
        if mode == "keyring":
            raise KeychainUnavailableError("SYMPHONY_CREDENTIAL_STORE=keyring requires an OS keychain")
        _PROBE_FAILED = True
        return None
    try:
        key = backend.get_key()
        if key is None and create:
            with file_lock(_symphony_home() / ".master.lock"):
                key = backend.get_key()
                if key is None:
                    key = secrets.token_bytes(KEY_BYTES)
                    backend.set_key(key)
        if key is not None:
            _CACHED_KEY = key
            _CACHED_BACKEND = backend.name
        return key
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
        if mode == "keyring":
            raise KeychainUnavailableError(f"OS keychain ({backend.name}) failed: {exc}") from exc
        _PROBE_FAILED = True
        return None


def _symphony_home() -> Path:
    override = os.environ.get("SYMPHONY_HOME", "").strip()
    return (Path(override) if override else Path.home() / ".symphony").expanduser().resolve()


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    key = base64.urlsafe_b64decode((text + "=" * (-len(text) % 4)).encode("ascii"))
    if len(key) != KEY_BYTES:
        raise ValueError("Master key has unexpected length")
    return key


def _select_backend() -> KeychainBackend | None:
    if _BACKEND_OVERRIDE is not None:
        return _BACKEND_OVERRIDE if _BACKEND_OVERRIDE.available() else None
    for candidate in (_MacOSKeychain(), _LinuxSecretTool(), _WindowsDPAPI()):
        if candidate.available():
            return candidate
    return None


class _MacOSKeychain:
    name = "macos-keychain"

    def available(self) -> bool:
        return sys.platform == "darwin" and shutil.which("security") is not None

    def get_key(self) -> bytes | None:
        proc = subprocess.run(
            ["security", "find-generic-password", "-s", _SERVICE, "-a", _ACCOUNT, "-w"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if proc.returncode == 44:
            return None
        if proc.returncode != 0:
            raise KeychainUnavailableError(proc.stderr.strip() or f"security exited {proc.returncode}")
        raw = proc.stdout.strip()
        return _b64u_decode(raw) if raw else None

    def set_key(self, key: bytes) -> None:
        script = f"add-generic-password -U -s {_SERVICE} -a {_ACCOUNT} -w {_b64u_encode(key)}\n"
        proc = subprocess.run(["security", "-i"], input=script, capture_output=True, text=True, check=False, timeout=10)
        if proc.returncode != 0:
            raise KeychainUnavailableError(proc.stderr.strip() or f"security -i exited {proc.returncode}")


class _LinuxSecretTool:
    name = "linux-secret-service"

    def available(self) -> bool:
        return (
            sys.platform.startswith("linux")
            and bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS"))
            and shutil.which("secret-tool") is not None
        )

    def get_key(self) -> bytes | None:
        proc = subprocess.run(
            ["secret-tool", "lookup", "service", _SERVICE, "account", _ACCOUNT],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if proc.returncode == 1 and not proc.stderr.strip():
            return None
        if proc.returncode != 0:
            raise KeychainUnavailableError(proc.stderr.strip() or f"secret-tool exited {proc.returncode}")
        raw = proc.stdout.strip()
        return _b64u_decode(raw) if raw else None

    def set_key(self, key: bytes) -> None:
        proc = subprocess.run(
            ["secret-tool", "store", "--label=Symphony credential master key", "service", _SERVICE, "account", _ACCOUNT],
            input=_b64u_encode(key),
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if proc.returncode != 0:
            raise KeychainUnavailableError(proc.stderr.strip() or f"secret-tool store exited {proc.returncode}")


class _WindowsDPAPI:
    name = "windows-dpapi"

    def available(self) -> bool:
        return sys.platform == "win32"

    def get_key(self) -> bytes | None:
        path = _symphony_home() / ".master.key.dpapi"
        if not path.is_file():
            return None
        key = _dpapi(path.read_bytes(), protect=False)
        if len(key) != KEY_BYTES:
            raise ValueError("Windows DPAPI master key has unexpected length")
        return key

    def set_key(self, key: bytes) -> None:
        atomic_write_private(_symphony_home() / ".master.key.dpapi", _dpapi(key, protect=True))


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    buf = ctypes.create_string_buffer(data, len(data))
    in_blob = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    out_blob = _Blob()
    if protect:
        ok = crypt32.CryptProtectData(ctypes.byref(in_blob), "Symphony", None, None, None, 0, ctypes.byref(out_blob))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob))
    if not ok:
        raise KeychainUnavailableError("Windows DPAPI operation failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)
