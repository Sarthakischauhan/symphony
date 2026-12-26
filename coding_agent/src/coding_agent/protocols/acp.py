"""Agent Client Protocol host: JSON-RPC 2.0 over stdio, one process, any number of sessions.

A thin translator. Events become ``session/update`` notifications, a question
becomes ``session/request_permission``, and the client's prompt, cancel and
permission reply become ``CoreHarness.submit`` ops.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

from coding_agent.addons.skills.invoke import prepare_turn
from coding_agent.agent import build_agent
from coding_agent.config.config import ensure_spawn_settings
from coding_agent.config.credentials import load_provider_env
from coding_agent.protocols.framing import (
    InvalidJsonError,
    NonObjectFrameError,
    parse_json_line,
    read_stdin_line,
    redirect_stdout_to_stderr,
    write_json_line,
)
from core_harness import (
    Answer,
    EventSink,
    HarnessCancelled,
    HarnessLimitExceeded,
    HumanInteraction,
    Interrupt,
)

PROTOCOL_VERSION = 1
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603

TOOL_KINDS = {"read_file": "read", "read_thread": "read", "write_file": "edit", "patch": "edit", "bash": "execute", "search": "search",
              "web_search": "fetch", "spawn_agent": "think"}
# How an answer choice reads to a client that only knows ACP option kinds.
OPTION_KINDS = {"allow once": "allow_once", "allow": "allow_once", "always allow": "allow_always",
                "deny": "reject_once", "decline": "reject_once"}
STOP_FOR_LIMIT = {"max_turns": "max_turn_requests", "max_tokens": "max_tokens"}

# --- translation (pure) ---------------------------------------------------------------


def _text(text: Any) -> Dict[str, Any]:
    return {"type": "text", "text": str(text)}


def _raw_input(arguments: Any) -> Dict[str, Any] | None:
    """Tool arguments as an object; providers send them as a JSON string."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return None
    return dict(arguments) if isinstance(arguments, Mapping) else None


def session_updates(event_type: str, payload: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """The ``session/update`` bodies for one event. Only the root agent is narrated."""
    if payload.get("parent_id"):
        return []
    if event_type in {"text_delta", "reasoning_delta"}:
        kind = "agent_message_chunk" if event_type == "text_delta" else "agent_thought_chunk"
        return [{"sessionUpdate": kind, "content": _text(payload.get("delta") or "")}]
    if event_type == "message_injected" and payload.get("source") == "user":
        content = payload.get("content")
        return [{"sessionUpdate": "user_message_chunk", "content": _text(content if isinstance(content, str) else "")}]
    if event_type == "context":
        used, size = payload.get("tokens_used"), payload.get("context_limit")
        return [{"sessionUpdate": "usage_update", "used": used, "size": size}] \
            if isinstance(used, int) and isinstance(size, int) else []
    call_id = str(payload.get("tool_call_id") or "")
    if not call_id:
        return []
    update: Dict[str, Any] = {"sessionUpdate": "tool_call_update", "toolCallId": call_id}
    raw = _raw_input(payload.get("arguments"))
    if event_type == "tool_call_started":
        name = str(payload.get("tool_name") or "tool")
        return [{"sessionUpdate": "tool_call", "toolCallId": call_id, "title": name,
                 "kind": TOOL_KINDS.get(name, "other"), "status": "pending"}]
    if event_type == "tool_call_arguments":
        return [] if raw is None else [{**update, "rawInput": raw}]
    if event_type == "tool_execution_started":
        return [{**update, "status": "in_progress", **({"rawInput": raw} if raw is not None else {})}]
    if event_type == "tool_execution_completed":
        result = str(payload.get("result") or "")
        return [{**update, "status": "failed" if payload.get("status") == "error" else "completed",
                 "content": [{"type": "content", "content": _text(result)}],
                 "rawOutput": {"result": result, "truncated": bool(payload.get("truncated"))}}]
    return []


def permission_request(session_id: str, payload: Mapping[str, Any]) -> Dict[str, Any]:
    """``session/request_permission`` params; option ids are choice positions."""
    choices = [str(choice) for choice in payload.get("choices") or []]
    return {
        "sessionId": session_id,
        "toolCall": {"toolCallId": str(payload.get("tool_call_id") or payload.get("request_id") or ""),
                     "title": str(payload.get("question") or "")},
        "options": [{"optionId": str(index), "name": choice, "kind": OPTION_KINDS.get(choice.casefold(), "allow_once")}
                    for index, choice in enumerate(choices)],
    }


def permission_answer(outcome: Any, payload: Mapping[str, Any]) -> str:
    """The chosen answer; a cancelled or unreadable outcome denies an approval, else takes the default."""
    choices = [str(choice) for choice in payload.get("choices") or []]
    fallback = "Deny" if payload.get("kind") == "approval" else str(payload.get("default") or "")
    if not isinstance(outcome, Mapping) or outcome.get("outcome") != "selected":
        return fallback
    try:
        return choices[int(str(outcome.get("optionId")))]
    except (ValueError, IndexError):
        return fallback


def prompt_text(blocks: Sequence[Any]) -> str:
    """Flatten ACP content blocks (text, resource links, embedded text resources)."""
    parts: List[str] = []
    for block in blocks:
        if not isinstance(block, Mapping):
            continue
        if block.get("type") == "text":
            parts.append(str(block.get("text") or ""))
        elif block.get("type") == "resource_link":
            parts.append(str(block.get("uri") or ""))
        elif block.get("type") == "resource":
            resource = block.get("resource")
            if isinstance(resource, Mapping) and isinstance(resource.get("text"), str):
                parts.append(f"{resource.get('uri') or ''}\n{resource['text']}".strip())
    return "\n\n".join(part for part in parts if part)


def stop_reason_for_limit(error: HarnessLimitExceeded) -> str:
    return STOP_FOR_LIMIT.get(str(error.limit), "end_turn")


# --- transport -------------------------------------------------------------------------


def write_message(message: Mapping[str, Any]) -> None:
    write_json_line(message, stream=sys.__stdout__)


class Connection:
    """Messages to the client, and replies to the requests we send it."""

    def __init__(self) -> None:
        self._next_id = 0
        self._waiting: Dict[int, asyncio.Future[Any]] = {}

    def notify(self, method: str, params: Mapping[str, Any]) -> None:
        write_message({"jsonrpc": "2.0", "method": method, "params": params})

    def respond(self, request_id: Any, result: Mapping[str, Any]) -> None:
        write_message({"jsonrpc": "2.0", "id": request_id, "result": result})

    def fail(self, request_id: Any, code: int, message: str) -> None:
        write_message({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})

    async def request(self, method: str, params: Mapping[str, Any]) -> Any:
        """Ask the client and wait for its result (``None`` if it errored)."""
        self._next_id += 1
        request_id = self._next_id
        reply = self._waiting[request_id] = asyncio.get_running_loop().create_future()
        write_message({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        try:
            return await reply
        finally:
            self._waiting.pop(request_id, None)

    def resolve(self, message: Mapping[str, Any]) -> None:
        reply = self._waiting.get(message.get("id"))  # type: ignore[arg-type]
        if reply is not None and not reply.done():
            reply.set_result(message.get("result"))


# --- server ------------------------------------------------------------------------------


class AcpSink(EventSink):
    """Events become ``session/update``; a question becomes a permission request answered as an op."""

    def __init__(self, connection: Connection) -> None:
        super().__init__()
        self.interaction = HumanInteraction(self)
        self.connection = connection
        self.session_id = ""
        self.submit: Any = None
        self._asking: set[asyncio.Task[None]] = set()

    async def deliver(self, event_type: str, payload: Dict[str, Any]) -> None:
        if event_type == "question_asked":
            task = asyncio.create_task(self._ask(payload))
            self._asking.add(task)
            task.add_done_callback(self._asking.discard)
            return
        for update in session_updates(event_type, payload):
            self.connection.notify("session/update", {"sessionId": self.session_id, "update": update})

    async def _ask(self, payload: Mapping[str, Any]) -> None:
        outcome: Any = None
        if payload.get("choices"):  # A free-text question has no options to offer; it takes its default.
            reply = await self.connection.request("session/request_permission",
                                                  permission_request(self.session_id, payload))
            outcome = reply.get("outcome") if isinstance(reply, Mapping) else None
        if callable(self.submit):
            self.submit(Answer(str(payload.get("request_id") or ""), permission_answer(outcome, payload)))


class Session:
    def __init__(self, agent: Any, sink: AcpSink) -> None:
        self.agent, self.sink = agent, sink
        self.run: asyncio.Task[None] | None = None

    @property
    def busy(self) -> bool:
        return self.run is not None and not self.run.done()


class Server:
    def __init__(self, *, model: str | None = None, unattended: bool = False) -> None:
        self.connection = Connection()
        self.sessions: Dict[str, Session] = {}
        self.model, self.unattended = model, unattended

    async def handle(self, message: Mapping[str, Any]) -> None:
        """Dispatch one client message: a reply to our request, or a method call."""
        method = message.get("method")
        if method is None:
            self.connection.resolve(message)
            return
        request_id = message.get("id")
        params = message.get("params") if isinstance(message.get("params"), Mapping) else {}
        handler = {"initialize": self._initialize, "session/new": self._new_session, "session/prompt": self._prompt,
                   "session/cancel": self._cancel, "_symphony/steer": self._steer}.get(str(method))
        if handler is None:
            if request_id is not None:
                self.connection.fail(request_id, METHOD_NOT_FOUND, f"method not found: {method}")
            return
        try:
            result = await handler(params, request_id)
        except ValueError as exc:
            if request_id is not None:
                self.connection.fail(request_id, INVALID_PARAMS, str(exc))
            return
        except Exception as exc:
            if request_id is not None:
                self.connection.fail(request_id, INTERNAL_ERROR, f"{type(exc).__name__}: {exc}")
            return
        if result is not None and request_id is not None:
            self.connection.respond(request_id, result)

    async def _initialize(self, params: Mapping[str, Any], request_id: Any) -> Dict[str, Any]:
        try:
            release = version("symphony-code")
        except PackageNotFoundError:
            release = "unknown"
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "agentCapabilities": {"loadSession": False,
                                  "promptCapabilities": {"image": False, "audio": False, "embeddedContext": True},
                                  "_meta": {"symphony": {"steer": True}}},
            "agentInfo": {"name": "symphony", "title": "Symphony", "version": release},
            "authMethods": [{
                "id": "symphony-provider",
                "name": "Connect a model provider",
                "description": "Configure Symphony in a terminal, then reconnect the editor.",
                "type": "terminal",
                "args": ["--setup"],
                "env": {},
            }],
        }

    async def _new_session(self, params: Mapping[str, Any], request_id: Any) -> Dict[str, Any]:
        cwd = params.get("cwd")
        if not isinstance(cwd, str) or not Path(cwd).is_absolute():
            raise ValueError("cwd must be an absolute path")
        workspace = Path(cwd)
        load_provider_env(workspace)
        sink = AcpSink(self.connection)
        config = ensure_spawn_settings(workspace, overrides={"unattended": True}) if self.unattended else None
        agent = build_agent(workspace=workspace, model_id=self.model, sink=sink, config=config, client="acp")
        sink.session_id, sink.submit = str(agent.session_id), agent.harness.submit
        self.sessions[sink.session_id] = Session(agent, sink)
        return {"sessionId": sink.session_id}

    def _session(self, params: Mapping[str, Any]) -> Session:
        session = self.sessions.get(str(params.get("sessionId") or ""))
        if session is None:
            raise ValueError("unknown sessionId")
        return session

    @staticmethod
    def _text(params: Mapping[str, Any]) -> str:
        blocks = params.get("prompt")
        text = prompt_text(blocks) if isinstance(blocks, list) else ""
        if not text.strip():
            raise ValueError("prompt has no text")
        return text

    async def _prompt(self, params: Mapping[str, Any], request_id: Any) -> None:
        session, text = self._session(params), self._text(params)
        if session.busy:
            self.connection.fail(request_id, INVALID_REQUEST, "a prompt is already running in this session")
            return
        session.run = asyncio.create_task(self._run(session, text, request_id))

    async def _run(self, session: Session, text: str, request_id: Any) -> None:
        """Run one prompt turn and answer the request with its stop reason."""
        try:
            await session.agent.run(prepare_turn(session.agent, text))
            stop = "end_turn"
        except (HarnessCancelled, asyncio.CancelledError):
            stop = "cancelled"
        except HarnessLimitExceeded as exc:
            stop = stop_reason_for_limit(exc)
        except Exception as exc:
            self.connection.fail(request_id, INTERNAL_ERROR, f"{type(exc).__name__}: {exc}")
            return
        self.connection.respond(request_id, {"stopReason": stop})

    async def _cancel(self, params: Mapping[str, Any], request_id: Any) -> None:
        self._session(params).agent.harness.submit(Interrupt("user_cancel"))

    async def _steer(self, params: Mapping[str, Any], request_id: Any) -> Dict[str, Any]:
        text, harness = self._text(params), self._session(params).agent.harness
        if not harness.running:
            return {"accepted": False}
        await harness.send(text)
        return {"accepted": True}

    async def shutdown(self) -> None:
        runs = [session.run for session in self.sessions.values() if session.busy]
        for run in runs:
            run.cancel()
        await asyncio.gather(*runs, return_exceptions=True)


async def serve(*, model: str | None = None, unattended: bool = False) -> int:
    server = Server(model=model, unattended=unattended)
    while True:
        line = await read_stdin_line(sys.stdin)
        if not line:
            await server.shutdown()
            return 0
        if not line.strip():
            continue
        try:
            message = parse_json_line(line)
        except InvalidJsonError:
            server.connection.fail(None, PARSE_ERROR, "invalid JSON")
            continue
        except NonObjectFrameError:
            server.connection.fail(None, INVALID_REQUEST, "message must be an object")
            continue
        await server.handle(message)


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="symphony acp")
    parser.add_argument("--setup", action="store_true", help="Open provider setup in a terminal and exit")
    parser.add_argument("--model")
    parser.add_argument("--unattended", action="store_true", help="Auto-approve tools subject to Symphony deny rules")
    args = parser.parse_args(argv)
    if args.setup:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            parser.error("--setup requires an interactive terminal")
        from coding_agent.tui.screens.onboard import OnboardApp
        from coding_agent.tui.stderr_guard import run_guarded

        workspace = Path.cwd()
        load_provider_env(workspace)
        return 0 if run_guarded(OnboardApp(workspace)) else 1
    redirect_stdout_to_stderr()
    return asyncio.run(serve(model=args.model, unattended=args.unattended))
