from __future__ import annotations

import logging
import secrets
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qs, urlsplit

from coding_agent.web.tokens import TokenError, read_token

logger = logging.getLogger(__name__)
TOKEN_HEADER = "x-symphony-token"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class Denied(Exception):
    """A request the policy refuses, with the HTTP status to answer it with."""

    def __init__(self, status: int, detail: str, *, challenge: str = "") -> None:
        super().__init__(detail)
        self.status = status
        self.challenge = challenge


class Access(Protocol):
    def check(self, headers: Mapping[str, str], query: str) -> None: ...


class LaunchCapability:
    def __init__(self, token: str) -> None:
        if not token:
            raise ValueError("A launch capability cannot be empty")
        self._token = token.encode()

    def check(self, headers: Mapping[str, str], query: str) -> None:
        supplied = headers.get(TOKEN_HEADER) or parse_qs(query).get("token", [""])[0]
        if not secrets.compare_digest(supplied.encode(), self._token):
            raise Denied(403, "Invalid capability")


class BearerToken:
    def __init__(self, path: Path) -> None:
        self.path = path

    def check(self, headers: Mapping[str, str], query: str) -> None:
        scheme, _, supplied = headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not supplied:
            raise Denied(401, "Bearer token required", challenge="Bearer")
        try:
            expected = read_token(self.path)
        except TokenError as exc:
            logger.error("Server token is unusable: %s", exc)
            raise Denied(503, "The server's token file is unusable") from None
        if not secrets.compare_digest(supplied.strip().encode(), expected.encode()):
            raise Denied(401, "Invalid bearer token", challenge='Bearer error="invalid_token"')


def server_origin(value: str) -> str:
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"not a valid origin: {value}") from exc
    host = parts.hostname or ""
    if not host or parts.username is not None or parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("give only a scheme, host and optional port, such as https://machine.tailnet.ts.net")
    if parts.scheme != "https" and not (parts.scheme == "http" and host in LOOPBACK_HOSTS):
        raise ValueError("must use https unless the host is loopback")
    name = f"[{host}]" if ":" in host else host
    default = {"https": 443, "http": 80}[parts.scheme]
    return f"{parts.scheme}://{name}" + (f":{port}" if port not in (None, default) else "")
