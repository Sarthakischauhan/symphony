"""An MCP server with events, for tests: in-process over HTTP, or on stdio when run as a script.

It speaks protocol revision 2026-07-28 by hand because the MCP SDK has no
events support. Cursors are positions in one list of everything that happened.
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterator, Optional

VERSION = "2026-07-28"
EVENTS = "io.modelcontextprotocol/events"
SUBSCRIPTION = "io.modelcontextprotocol/subscriptionId"
ISSUES = {
    "name": "issue.created",
    "title": "Issue opened",
    "description": "Fires when an issue is opened.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "repository": {"type": "string", "x-mcp-header": "Repository"},
            "label": {"type": "string", "enum": ["bug", "idea"]},
        },
        "required": ["repository"],
        "additionalProperties": False,
    },
    "payloadSchema": {"type": "object"},
}


class Refused(Exception):

    def __init__(self, code: int, message: str, **data: Any) -> None:
        super().__init__(message)
        self.error = {"code": code, "message": message, "data": data}


class EventServer:

    def __init__(self, *, delivery: tuple[str, ...] = ("push", "poll"), heartbeat_ms: int = 200, poll_ms: int = 50,
                 page: int = 50, replay: bool = True) -> None:
        self.types = [{**ISSUES, "delivery": list(delivery)}]
        self.heartbeat_ms, self.poll_ms, self.page, self.replay = heartbeat_ms, poll_ms, page, replay
        self.advertises = True
        self.happened: list[dict[str, Any]] = []
        self.oldest = 0
        self.requests: list[tuple[str, dict[str, Any], dict[str, str]]] = []
        self.refusal: Optional[Refused] = None
        self.streams: dict[Any, "queue.Queue[Optional[dict[str, Any]]]"] = {}
        self.lock = threading.RLock()

    def emit(self, event_id: str, repository: str = "acme/harbor", **data: Any) -> None:
        with self.lock:
            self.happened.append({"eventId": event_id, "name": "issue.created", "timestamp": "2026-12-29T10:00:00Z",
                                  "data": {"repository": repository, **data}})
            for stream in self.streams.values():
                stream.put({"wake": True})

    def forget(self) -> None:
        with self.lock:
            self.oldest = len(self.happened)

    def cut(self) -> None:
        self._tell(None)

    def silence(self) -> None:
        self._tell({"silent": True})

    def terminate(self, code: int, message: str, **data: Any) -> None:
        self._tell({"terminated": {"code": code, "message": message, "data": data}})

    def sent(self, method: str) -> list[dict[str, Any]]:
        return [params for name, params, _ in self.requests if name == method]

    def answer(self, method: str, params: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        self.requests.append((method, params, headers))
        done = {"resultType": "complete"}
        if method == "server/discover":
            extensions = {EVENTS: {}} if self.advertises else {}
            return {**done, "supportedVersions": [VERSION], "ttlMs": 0, "cacheScope": "private",
                    "capabilities": {"tools": {}, "extensions": extensions},
                    "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "events-fixture", "version": "1"}}}
        if method == "tools/list":
            schema = {"type": "object", "properties": {"id": {"type": "string"}}}
            return {**done, "tools": [{"name": name, "inputSchema": schema} for name in ("emit", "die")], "ttlMs": 0, "cacheScope": "private"}
        if method == "tools/call" and params["name"] == "die":
            os._exit(1)
        if method == "tools/call":
            self.emit(params["arguments"]["id"])
            return {**done, "content": [{"type": "text", "text": "emitted"}]}
        if method == "events/list":
            return {**done, "events": self.types}
        if method == "events/poll":
            self.check(params)
            return {**done, **self.read(params, self.page), "nextPollMs": self.poll_ms}
        raise Refused(-32601, f"Method not found: {method}")

    def check(self, params: dict[str, Any]) -> None:
        if self.refusal is not None:
            raise self.refusal
        if all(event["name"] != params.get("name") for event in self.types):
            raise Refused(-32023, "Unknown event", kind="event")
        cursor = params.get("cursor")
        if cursor is not None and not str(cursor).isdigit():
            raise Refused(-32602, "Bad cursor", field="cursor")

    def read(self, params: dict[str, Any], limit: int) -> dict[str, Any]:
        with self.lock:
            end, cursor = len(self.happened), params.get("cursor")
            start = end if cursor is None else int(cursor)
            truncated = not self.oldest <= start <= end
            start = max(start, self.oldest) if start <= end else end
            taken = self.happened[start:start + limit]
            wanted = params.get("arguments", {}).get("repository")
            events = [event for event in taken if event["data"]["repository"] == wanted]
            position = str(start + len(taken)) if self.replay else None
            return {"events": events, "cursor": position, "truncated": truncated, "hasMore": start + len(taken) < end}

    def stream(self, request_id: Any, params: dict[str, Any]) -> Iterator[dict[str, Any]]:
        self.check(params)
        if "push" not in self.types[0]["delivery"]:
            raise Refused(-32026, "Unsupported", feature="deliveryMode", value="push")
        wakes: "queue.Queue[Optional[dict[str, Any]]]" = queue.Queue()
        with self.lock:
            self.streams[request_id] = wakes
            first = self.read({**params}, 0)
            at = first["cursor"] if first["cursor"] is not None else str(len(self.happened))
        meta = {"_meta": {SUBSCRIPTION: request_id}}

        def note(kind: str, **body: Any) -> dict[str, Any]:
            return {"jsonrpc": "2.0", "method": f"notifications/events/{kind}", "params": {**body, **meta}}

        shown = lambda position: position if self.replay else None  # noqa: E731
        try:
            yield note("active", cursor=shown(at), truncated=first["truncated"], heartbeatMs=self.heartbeat_ms)
            while True:
                while True:
                    batch = self.read({**params, "cursor": at}, 1)
                    moved = str(max(int(at), self.oldest) + 1) if int(at) < len(self.happened) else at
                    for event in batch["events"]:
                        yield note("event", **event, cursor=shown(moved))
                    if moved == at:
                        break
                    at = moved
                try:
                    told = wakes.get(timeout=self.heartbeat_ms / 1000)
                except queue.Empty:
                    yield note("heartbeat", cursor=shown(at))
                    continue
                if told is None:
                    return
                if "silent" in told:
                    time.sleep(self.heartbeat_ms * 6 / 1000)
                    return
                if "terminated" in told:
                    yield note("terminated", error=told["terminated"])
                    yield {"jsonrpc": "2.0", "id": request_id, "result": {"resultType": "complete", **meta}}
                    return
        finally:
            with self.lock:
                self.streams.pop(request_id, None)

    def _tell(self, told: Optional[dict[str, Any]]) -> None:
        with self.lock:
            for stream in self.streams.values():
                stream.put(told)


class HttpFixture:

    def __init__(self, server: EventServer, port: int = 0) -> None:
        self.server = server
        self.closed = False
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_: Any) -> None:
                return None

            def do_GET(self) -> None:
                self.send_error(405)

            do_DELETE = do_GET

            def do_POST(self) -> None:
                if fixture.closed:
                    self.close_connection = True
                    return
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                headers = {key.lower(): value for key, value in self.headers.items()}
                method, params = body["method"], body.get("params") or {}
                if method in {"events/poll", "events/stream"} and headers.get("mcp-name") != params.get("name"):
                    return self._json({"error": {"code": -32020, "message": "HeaderMismatch"}, "id": body["id"]}, 400)
                try:
                    if method == "events/stream":
                        server.requests.append((method, params, headers))
                        return self._stream(server.stream(body["id"], params))
                    self._json({"id": body["id"], "result": server.answer(method, params, headers)})
                except Refused as exc:
                    self._json({"id": body.get("id"), "error": exc.error})

            def _json(self, message: dict[str, Any], status: int = 200) -> None:
                raw = json.dumps({"jsonrpc": "2.0", **message}).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _stream(self, frames: Iterator[dict[str, Any]]) -> None:
                first = next(frames)
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("connection", "close")
                self.end_headers()
                try:
                    self._frame(first)
                    for frame in frames:
                        self._frame(frame)
                except OSError:
                    frames.close()  # type: ignore[attr-defined]
                self.close_connection = True

            def _frame(self, frame: dict[str, Any]) -> None:
                self.wfile.write(f"data: {json.dumps(frame)}\n\n".encode())
                self.wfile.flush()

        class Quiet(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, *_: Any) -> None:
                return None

        self.http = Quiet(("127.0.0.1", port), Handler)
        self.port = self.http.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def __enter__(self) -> "HttpFixture":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.server.cut()
        self.http.shutdown()
        self.http.server_close()


def stdio(server: EventServer, read: Any, write: Callable[[str], Any]) -> None:
    lock = threading.Lock()

    def send(message: dict[str, Any]) -> None:
        with lock:
            write(json.dumps(message) + "\n")

    def follow(request_id: Any, params: dict[str, Any]) -> None:
        try:
            for frame in server.stream(request_id, params):
                send(frame)
        except Refused as exc:
            send({"jsonrpc": "2.0", "id": request_id, "error": exc.error})

    for line in read:
        body = json.loads(line)
        method, params = body["method"], body.get("params") or {}
        if method == "notifications/cancelled":
            stream = server.streams.get(params.get("requestId"))
            if stream is not None:
                stream.put(None)
        elif method == "events/stream":
            threading.Thread(target=follow, args=(body["id"], params), daemon=True).start()
        elif "id" in body:
            try:
                send({"jsonrpc": "2.0", "id": body["id"], "result": server.answer(method, params, {})})
            except Refused as exc:
                send({"jsonrpc": "2.0", "id": body["id"], "error": exc.error})


if __name__ == "__main__":
    stdio(EventServer(delivery=("push",)), sys.stdin, lambda text: (sys.stdout.write(text), sys.stdout.flush()))
