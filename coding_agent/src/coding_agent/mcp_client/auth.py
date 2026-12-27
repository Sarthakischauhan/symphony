"""OAuth for remote MCP servers, through the SDK's ``OAuthClientProvider``.

The SDK runs discovery, dynamic client registration, PKCE and token refresh.
Symphony supplies three things: a token store on disk (one 0600 JSON file per
server), a redirect handler that opens the browser, and a callback handler
that waits for the authorization server to redirect back to a local port.

A background connect must never open a browser on its own, so the redirect
handler raises :class:`NeedsAuth` unless the connect was started by an
explicit sign-in (``/mcp`` in the TUI or ``symphony mcp login``).
"""

from __future__ import annotations

import asyncio
import json
import webbrowser
from pathlib import Path
from typing import Awaitable, Callable, Optional
from urllib.parse import parse_qs, urlparse

from core_ai.secrets.crypto import SecretDecryptionError, decrypt_json, encrypt_json
from core_ai.secrets.files import atomic_write_private, file_lock
from mcp.client.auth import OAuthClientProvider
from mcp.shared.auth import (
    AuthorizationCodeResult,
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthToken,
)

from coding_agent.config.paths import symphony_dir
from coding_agent.mcp_client.manager import NeedsAuth, Opener

CALLBACK_PATH = "/mcp/oauth/callback"
_MCP_AAD_PREFIX = "symphony:mcp-auth:v1:"
_DONE_PAGE = (
    b"<!doctype html><meta charset=utf-8><title>Symphony</title>"
    b"<body style='font-family:system-ui;padding:3rem'>"
    b"<h2>Signed in.</h2><p>You can close this tab and return to Symphony.</p>"
)


def auth_dir() -> Path:
    return symphony_dir() / "mcp" / "auth"


class FileTokenStorage:

    def __init__(self, server: str, url: str, root: Optional[Path] = None) -> None:
        self.server = server
        self.path = (root or auth_dir()) / f"{server}.json"
        self.url = url

    @property
    def _aad(self) -> str:
        return f"{_MCP_AAD_PREFIX}{self.server}"

    def _load(self, *, strict: bool = False) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        try:
            data = decrypt_json(raw, aad=self._aad)
        except SecretDecryptionError:
            if strict:
                raise
            return {}
        if not isinstance(data, dict) or data.get("url") != self.url:
            return {}
        return data

    def _save(self, key: str, value: dict) -> None:
        with file_lock(self.path.with_suffix(".lock")):
            data = self._load(strict=True)
            data["url"] = self.url
            data[key] = value
            stored = encrypt_json(data, aad=self._aad)
            atomic_write_private(self.path, json.dumps(stored, indent=2) + "\n")

    def has_tokens(self) -> bool:
        return bool(self._load().get("tokens"))

    def clear(self) -> bool:
        try:
            self.path.unlink()
            return True
        except FileNotFoundError:
            return False

    async def get_tokens(self) -> OAuthToken | None:
        raw = self._load().get("tokens")
        return OAuthToken.model_validate(raw) if raw else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self._save("tokens", tokens.model_dump(mode="json", exclude_none=True))

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raw = self._load().get("client_info")
        return OAuthClientInformationFull.model_validate(raw) if raw else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._save("client_info", client_info.model_dump(mode="json", exclude_none=True))


class CallbackServer:

    def __init__(self, port: int) -> None:
        self.port = port
        self._server: Optional[asyncio.base_events.Server] = None
        self._result: Optional[asyncio.Future[AuthorizationCodeResult]] = None

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.port}{CALLBACK_PATH}"

    async def start(self) -> None:
        if self._server is not None:
            return
        self._result = asyncio.get_running_loop().create_future()
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = (await asyncio.wait_for(reader.readline(), 10)).decode("latin-1")
            while (await asyncio.wait_for(reader.readline(), 10)) not in (b"\r\n", b"\n", b""):
                pass
            _method, _, rest = line.partition(" ")
            target = rest.partition(" ")[0]
            parsed = urlparse(target)
            if parsed.path != CALLBACK_PATH:
                writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            query = parse_qs(parsed.query)
            error = (query.get("error") or [""])[0]
            body = _DONE_PAGE if not error else f"Sign-in failed: {error}".encode()
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                + body
            )
            if self._result is not None and not self._result.done():
                if error:
                    self._result.set_exception(RuntimeError(f"authorization failed: {error}"))
                else:
                    self._result.set_result(AuthorizationCodeResult(
                        code=(query.get("code") or [""])[0],
                        state=(query.get("state") or [None])[0],
                        iss=(query.get("iss") or [None])[0],
                    ))
        except (asyncio.TimeoutError, ConnectionError):
            pass
        finally:
            try:
                await writer.drain()
            except ConnectionError:
                pass
            writer.close()

    async def wait(self, timeout: float) -> AuthorizationCodeResult:
        assert self._result is not None
        try:
            return await asyncio.wait_for(asyncio.shield(self._result), timeout)
        except asyncio.TimeoutError:
            raise RuntimeError(f"no sign-in completed within {int(timeout)}s") from None

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None


async def open_in_browser(url: str) -> None:
    await asyncio.to_thread(webbrowser.open, url)


class OAuthSession:

    def __init__(
        self,
        server: str,
        url: str,
        *,
        port: int,
        scope: Optional[str] = None,
        interactive: bool = False,
        opener: Optional[Opener] = None,
        on_authorize_url: Optional[Callable[[str], Awaitable[None]]] = None,
        root: Optional[Path] = None,
        login_timeout: float = 300.0,
    ) -> None:
        self.storage = FileTokenStorage(server, url, root)
        self.callback = CallbackServer(port)
        self.interactive = interactive
        self.opener = opener or open_in_browser
        self.on_authorize_url = on_authorize_url
        self.login_timeout = login_timeout
        self.provider = OAuthClientProvider(
            server_url=url,
            client_metadata=OAuthClientMetadata(
                client_name=f"Symphony ({server})",
                redirect_uris=[self.callback.redirect_uri],
                grant_types=["authorization_code", "refresh_token"],
                response_types=["code"],
                token_endpoint_auth_method="none",
                scope=scope,
            ),
            storage=self.storage,
            redirect_handler=self._redirect,
            callback_handler=self._callback,
        )

    async def _redirect(self, authorization_url: str) -> None:
        if not self.interactive:
            raise NeedsAuth("sign-in required")
        await self.callback.start()
        if self.on_authorize_url is not None:
            await self.on_authorize_url(authorization_url)
        await self.opener(authorization_url)

    async def _callback(self) -> AuthorizationCodeResult:
        try:
            return await self.callback.wait(self.login_timeout)
        finally:
            await self.callback.close()

    async def close(self) -> None:
        await self.callback.close()
