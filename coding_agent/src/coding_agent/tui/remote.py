"""The TUI as a client of a running ``symphony web`` server, over HTTP and SSE.

With ``symphony --server URL`` the TUI builds no agent of its own. It opens a
session on the server, follows that session's event stream
(``GET /api/sessions/<id>/events``), and turns each SSE frame into the same
``HarnessEvent`` the in-process sink posts. Prompts, answers and interrupts go
back as JSON requests to core_server's run routes under ``/api/runs``.

The server answers only on its exact loopback origin and wants the per-launch
capability that ``symphony web`` prints in its URL fragment
(``http://127.0.0.1:<port>/#<token>``), sent as ``X-Symphony-Token``.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urlsplit

import httpx

from core_ai.types import Content

TOKEN_ENV = "SYMPHONY_SERVER_TOKEN"
TOKEN_HEADER = "X-Symphony-Token"
LOOPBACK = "127.0.0.1"
# The session stream's own end-of-run frame (``SessionSink.end_run``).
DONE = "done"


class RemoteError(RuntimeError):
    """The server refused a request or could not be reached."""


@dataclass(frozen=True)
class ServerAddress:
    """A ``symphony web`` origin and its capability token."""

    origin: str
    token: str


def parse_server_url(url: str, *, env: Optional[dict[str, str]] = None) -> ServerAddress:
    """The origin and token of ``url``, as ``symphony web`` prints it: ``http://127.0.0.1:<port>/#<token>``.

    Without a fragment the token is read from ``SYMPHONY_SERVER_TOKEN``. Only
    plain-HTTP loopback origins are accepted: the token travels in a header,
    unencrypted, and the server checks the exact ``Host``.
    """
    parts = urlsplit(url.strip())
    if parts.scheme != "http" or parts.hostname != LOOPBACK or parts.port is None:
        raise ValueError(f"--server must be http://{LOOPBACK}:<port>, as `symphony web` prints it")
    token = parts.fragment or (env if env is not None else os.environ).get(TOKEN_ENV, "")
    if not token:
        raise ValueError(f"--server needs the token: pass the URL with its #token, or set {TOKEN_ENV}")
    return ServerAddress(origin=f"http://{LOOPBACK}:{parts.port}", token=token)


def content_text(content: Content) -> str:
    """The prompt text of ``content``; ``ValueError`` when it carries images.

    Image runs have their own route (``/api/sessions/<id>/runs``); the TUI
    does not send attachments to a server yet.
    """
    if isinstance(content, str):
        return content
    if any(part.get("type") != "text" for part in content):
        raise ValueError("Images are not sent to a server yet; remove the attachment and try again.")
    return "".join(str(part.get("text") or "") for part in content)


async def sse_frames(lines: AsyncIterator[str]) -> AsyncIterator[tuple[str, str, str]]:
    """``(id, event, data)`` for each SSE frame in ``lines``; comments and empty frames are skipped."""
    event_id, event, data = "", "", []
    async for line in lines:
        if not line:
            if data:
                yield event_id, event or "message", "\n".join(data)
            event_id, event, data = "", "", []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "id":
            event_id = value
        elif field == "event":
            event = value
        elif field == "data":
            data.append(value)
    if data:
        yield event_id, event or "message", "\n".join(data)


EventHandler = Callable[[str, dict[str, Any]], None]


class RemoteSession:
    """One session held by a ``symphony web`` server, driven from the TUI.

    ``open`` creates or resumes the session; ``follow`` streams its events to
    a handler until the stream ends; ``run`` starts a prompt and waits for the
    stream's ``done`` frame for that run.
    """

    def __init__(self, address: ServerAddress, *, client: Optional[httpx.AsyncClient] = None) -> None:
        self.address = address
        self._client = client or httpx.AsyncClient(
            base_url=address.origin,
            # The event stream stays open between runs.
            timeout=httpx.Timeout(30.0, read=None),
        )
        self._client.headers[TOKEN_HEADER] = address.token
        self.session_id = ""
        self.model = ""
        self.run_id = ""
        self._cursor = ""
        self._done: dict[str, asyncio.Future[dict[str, Any]]] = {}

    async def _request(self, method: str, path: str, body: Optional[dict[str, Any]] = None) -> Any:
        try:
            # Every mutation is JSON with a body: the server's guard refuses empty ones.
            response = await self._client.request(method, path, json=body if method != "GET" else None)
        except httpx.HTTPError as exc:
            raise RemoteError(f"Server unreachable at {self.address.origin} ({exc})") from exc
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail")
            except ValueError:
                detail = response.text
            raise RemoteError(f"{method} {path}: {response.status_code} {detail}")
        return response.json() if response.content else None

    async def info(self) -> dict[str, Any]:
        """The server's workspace: ``path``, ``display``, ``name`` and ``branch``."""
        return await self._request("GET", "/api/info")

    async def open(self, *, session_id: Optional[str] = None, model: Optional[str] = None) -> str:
        """Create a session, or resume ``session_id``; returns its id and sets the stream cursor."""
        body = {"model": model} if model else {}
        if session_id:
            opened = await self._request("POST", f"/api/sessions/{session_id}/resume", body)
        else:
            opened = await self._request("POST", "/api/sessions", body)
        self.session_id = str(opened["session_id"])
        self.model = str(opened.get("model") or "")
        view = await self._request("GET", f"/api/sessions/{self.session_id}")
        self._cursor = f"{self.session_id}:{view['hold']}:{int(view.get('cursor') or 0)}"
        return self.session_id

    async def follow(self, handle: EventHandler) -> None:
        """Hand every event of the session to ``handle`` until the server ends the stream.

        ``done`` frames resolve the matching ``run`` call and are not handed on.
        """
        if not self.session_id:
            raise RemoteError("Open a session before following it")
        path = f"/api/sessions/{self.session_id}/events"
        try:
            async with self._client.stream("GET", path, params={"after": self._cursor}) as response:
                if response.status_code >= 400:
                    await response.aread()
                    raise RemoteError(f"GET {path}: {response.status_code} {response.text}")
                async for event_id, event_type, data in sse_frames(response.aiter_lines()):
                    if event_id:
                        self._cursor = event_id
                    try:
                        frame = json.loads(data)
                    except ValueError:
                        continue
                    payload = frame.get("payload") if isinstance(frame, dict) else None
                    payload = payload if isinstance(payload, dict) else {}
                    name = str(frame.get("event_type") or event_type) if isinstance(frame, dict) else event_type
                    if name == DONE:
                        self._finish(payload)
                        continue
                    handle(name, payload)
        except httpx.HTTPError as exc:
            raise RemoteError(f"Event stream from {self.address.origin} ended ({exc})") from exc
        finally:
            # Nothing more will arrive: release anyone waiting on a run.
            for run_id in list(self._done):
                self._finish({"run_id": run_id, "status": "failed", "error": "Event stream closed"})

    def _finish(self, payload: dict[str, Any]) -> None:
        waiter = self._done.pop(str(payload.get("run_id") or ""), None)
        if waiter is not None and not waiter.done():
            waiter.set_result(payload)

    async def run(self, content: Content) -> dict[str, Any]:
        """Start one prompt on the session and wait for its ``done`` frame: ``run_id``, ``status``, ``error``."""
        message = content_text(content)
        accepted = await self._request("POST", "/api/runs", {"message": message, "session_id": self.session_id})
        run_id = str(accepted["run_id"])
        waiter = self._done.setdefault(run_id, asyncio.get_running_loop().create_future())
        self.run_id = run_id
        try:
            return await waiter
        finally:
            self._done.pop(run_id, None)
            if self.run_id == run_id:
                self.run_id = ""

    async def answer(self, request_id: str, value: str) -> bool:
        """Answer an open question of the run in progress; False with no run or a stale question (409)."""
        if not self.run_id:
            return False
        try:
            await self._request("POST", f"/api/runs/{self.run_id}/answer", {"request_id": request_id, "value": value})
        except RemoteError as exc:
            if ": 409 " in str(exc):
                return False
            raise
        return True

    async def interrupt(self) -> bool:
        """Stop the run in progress; False with no run, or once it has finished."""
        if not self.run_id:
            return False
        reply = await self._request("POST", f"/api/runs/{self.run_id}/interrupt", {})
        return bool(reply and reply.get("interrupted"))

    async def close(self) -> None:
        await self._client.aclose()


__all__ = [
    "RemoteError",
    "RemoteSession",
    "ServerAddress",
    "TOKEN_ENV",
    "content_text",
    "parse_server_url",
    "sse_frames",
]
