"""Loopback request policy for Symphony Web, in front of every route.

Exact ``Host`` stops DNS rebinding. ``Origin``, Fetch Metadata and a random
per-launch capability stop cross-site requests, including form and SSE
requests. Mutations must be JSON and within a size limit. Every response
gets the app's CSP, ``nosniff`` and ``no-referrer``.

Artifact files (``/artifacts/...``) are requested from inside a sandboxed
frame, an opaque origin that cannot carry the token, so only ``Host`` is
checked here; their route checks the read-only capability in the path.
"""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any
from urllib.parse import parse_qs

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

APP_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https://models.dev/logos/; "
    "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
ARTIFACT_ROUTE = "artifacts"
TOKEN_HEADER = "x-symphony-token"
# A run with images: at most 8 images of under 20 MiB each, base64 (4/3) plus the prompt.
MAX_ATTACHMENTS = 8
MAX_IMAGE_BYTES = 20 * 1024 * 1024
PROMPT_LIMIT = MAX_ATTACHMENTS * (MAX_IMAGE_BYTES * 4 // 3 + 1024) + 1024 * 1024
BODY_LIMIT = 1024 * 1024
IMAGE_RUN = re.compile(r"/api/sessions/[^/]+/runs")


class Denied(Exception):
    """A request the policy refuses, with the HTTP status to answer it with."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status


class WebGuard:
    """ASGI middleware enforcing the policy above for ``origin`` (``http://127.0.0.1:<port>``)."""

    def __init__(self, app: ASGIApp, *, origin: str, token: str) -> None:
        self.app = app
        self.origin = origin
        self.host = origin.removeprefix("http://")
        self.token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        try:
            self.check(scope)
        except Denied as exc:
            await _reject(send, exc.status, str(exc))
            return

        async def secured(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = _secure(list(message.get("headers", [])))
            await send(message)

        await self.app(scope, receive, secured)

    def check(self, scope: Scope) -> None:
        """Raise ``Denied`` unless the request passes the Host, Origin, Fetch Metadata, body and capability checks."""
        headers = {name.decode("latin-1").lower(): value.decode("latin-1") for name, value in scope["headers"]}
        path: str = scope["path"]
        if headers.get("host") != self.host:
            raise Denied(403, "Invalid Host")
        if path.split("/")[1:2] == [ARTIFACT_ROUTE]:
            return
        origin = headers.get("origin")
        if origin and origin != self.origin:
            raise Denied(403, "Invalid Origin")
        if headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
            raise Denied(403, "Cross-site request denied")
        if scope["method"] not in ("GET", "HEAD"):
            if headers.get("content-type") != "application/json":
                raise Denied(403, "JSON content type required")
            limit = PROMPT_LIMIT if IMAGE_RUN.fullmatch(path) else BODY_LIMIT
            try:
                length = int(headers.get("content-length", "0"))
            except ValueError:
                length = 0
            if not 0 < length <= limit:
                raise Denied(413 if length > limit else 400,
                             f"Request must be between 1 byte and {limit // (1024 * 1024)} MiB")
        if path.startswith("/api/"):
            query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
            supplied = headers.get(TOKEN_HEADER) or query.get("token", [""])[0]
            if not secrets.compare_digest(supplied, self.token):
                raise Denied(403, "Invalid capability")


def _secure(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """Add the policy headers a route did not set itself (artifact files set a sandbox CSP)."""
    present = {name.lower() for name, _ in headers}
    policy = [
        (b"cache-control", b"no-store"),
        (b"x-content-type-options", b"nosniff"),
        (b"referrer-policy", b"no-referrer"),
        (b"content-security-policy", APP_CSP.encode()),
    ]
    return [*[(name, value) for name, value in headers if name.lower() != b"cache-control"],
            *[(name, value) for name, value in policy if name == b"cache-control" or name not in present]]


async def _reject(send: Send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode()
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": _secure([(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]),
    })
    await send({"type": "http.response.body", "body": body})


__all__ = ["APP_CSP", "ARTIFACT_ROUTE", "MAX_ATTACHMENTS", "MAX_IMAGE_BYTES", "PROMPT_LIMIT", "WebGuard"]
