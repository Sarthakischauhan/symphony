"""Line-delimited JSON protocol for external agent managers (Zeron).

Only protocol frames go to stdout. Each process serves one session; a host
sends ``run``/``steer``/``answer``/``interrupt`` commands and typed requests,
and reads events, input requests, and one reply frame per ``request_id``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Mapping, Sequence

from core_ai.content import image_part_from_bytes, sniff_image_media_type
from core_ai.registry import ModelRegistry
from core_ai.types import Content

from coding_agent.agent import CodingAgent, build_agent
from coding_agent.config.config import ensure_spawn_settings
from coding_agent.config.credentials import load_provider_env
from coding_agent.protocols import commands
from coding_agent.protocols.requests import (
    PROTOCOL_VERSION,
    artifact_get,
    artifact_list,
    ready_frame,
    select_model,
    session_checkpoints,
    session_fork,
    session_history,
    session_list,
)
from coding_agent.widget_fields import EventFields
from core_harness import Answer, EventSink, HumanInteraction, Interrupt, UserInput

CLIENTS = ("zeron",)  # Symphony Web runs agents in process; stdio serves Zeron.
APPROVAL_FIELDS = ("target", "detail", "bytes")  # lifted from an approval's metadata onto input_requested
_QUESTION_FIELDS = ("request_id", "question", "choices", "default", "kind")
Frame = Dict[str, Any]


def write_frame(frame: Mapping[str, Any]) -> None:
    sys.__stdout__.write(json.dumps(frame, default=str, ensure_ascii=False) + "\n")
    sys.__stdout__.flush()


def user_content(prompt: str, attachments: Sequence[str]) -> Content:
    """The prompt plus up to eight staged images (each a regular file under 20 MiB)."""
    if not attachments:
        return prompt
    if len(attachments) > 8:
        raise ValueError("at most eight images can be attached")
    images = []
    for raw in attachments:
        path = Path(raw).expanduser().resolve(strict=True)
        if not path.is_file() or path.stat().st_size > 20 * 1024 * 1024:
            raise ValueError("attachment must be a regular image under 20 MiB")
        payload = path.read_bytes()
        media = sniff_image_media_type(payload, filename=path.name)
        if media is None:
            raise ValueError(f"unsupported image: {path.name}")
        images.append(image_part_from_bytes(payload, media_type=media, filename=path.name))
    markers = [f"[Image {number}]" for number in range(1, len(images) + 1)]
    if not all(marker in prompt for marker in markers):
        return [{"type": "text", "text": prompt}, *images]
    # A composer marks where each image goes ([Image 1], [Image 2], ...): each goes in its place.
    parts: list[dict[str, Any]] = []
    rest = prompt
    for marker, image in zip(markers, images):
        before, _marker, rest = rest.partition(marker)
        if before:
            parts.append({"type": "text", "text": before})
        parts.append(image)
    if rest:
        parts.append({"type": "text", "text": rest})
    return parts


class StdioSink(EventSink):
    """Each event becomes an ``event`` frame with widget fields added.

    A ``question_asked`` event is followed by an ``input_requested`` frame for
    protocol-2 hosts; approvals also carry ``target``, ``detail`` and ``bytes``.
    """

    def __init__(self) -> None:
        super().__init__()
        self.interaction = HumanInteraction(self)
        self.fields = EventFields()

    async def deliver(self, event_type: str, payload: Dict[str, Any]) -> None:
        for name, body in self.fields.apply(event_type, payload):
            write_frame({"type": "event", "event": name, "payload": body})
            if name != "question_asked":
                continue
            frame: Frame = {"type": "input_requested", **{key: body.get(key) for key in _QUESTION_FIELDS},
                            "metadata": {key: value for key, value in body.items() if key not in _QUESTION_FIELDS}}
            if body.get("kind") == "approval":
                frame.update({key: body.get(key) for key in APPROVAL_FIELDS})
            write_frame(frame)


def model_catalog(registry: ModelRegistry, request_id: str) -> Frame:
    """Configured providers' models, the default first."""
    import core_ai

    namespaces = registry.namespaces()
    models = [{"id": info.full_id, "label": info.id, "provider": info.provider, "description": info.provider,
               "context_limit": info.context_limit,
               "reasoning_levels": [level for level, _ in info.thinking_level_map if level != "off"]}
              for info in registry.models() if info.provider in namespaces]
    default = core_ai.default_model_id(registry)
    provider, _, label = default.partition(":")
    selected = next((item for item in models if item["id"] == default), None) or {
        "id": default, "label": label or default, "provider": provider or default,
        "description": "Symphony default", "context_limit": None, "reasoning_levels": []}
    return {"type": "models", "request_id": request_id, "default": default, "protocol_version": PROTOCOL_VERSION,
            "models": [selected, *[item for item in models if item["id"] != default]]}


# --- requests ----------------------------------------------------------------------


def _target(command: Mapping[str, Any], kind: str, default: str | None, key: str = "session_id") -> str:
    value = command.get(key, default)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{kind} requires {key}" if default is None else f"{kind} {key} must be a non-empty string")
    return value


def _request_handlers(agent: CodingAgent, workspace: Path, run: Callable[[], bool]):
    """Typed requests: each gets one reply frame with its ``request_id`` (or an error frame)."""

    def change_model(request_id: str, command: Mapping[str, Any]) -> Frame:
        selected = command.get("model")
        if not isinstance(selected, str) or not selected:
            raise ValueError("model requires a model id")
        if run():
            raise RuntimeError("model cannot change during an active run")
        return select_model(agent, request_id, selected)

    def commands_frame(request_id: str, command: Mapping[str, Any]) -> Frame:
        return {"type": "commands", "request_id": request_id, "protocol_version": PROTOCOL_VERSION,
                "commands": commands.catalog(workspace, agent.user_addons.surface.slash_commands)}

    current = agent.session_id
    handlers: Dict[str, Callable[[str, Mapping[str, Any]], Frame | Awaitable[Frame]]] = {
        "model/list": lambda rid, cmd: model_catalog(agent.registry, rid),
        "command/list": commands_frame,
        "artifacts_list": lambda rid, cmd: artifact_list(agent, rid, _target(cmd, "artifacts_list", current)),
        "artifacts_get": lambda rid, cmd: artifact_get(agent, rid, _target(cmd, "artifacts_get", current),
                                                       _target(cmd, "artifacts_get", None, "artifact_id")),
        "session/list": lambda rid, cmd: session_list(agent, rid),
        "session/history": lambda rid, cmd: session_history(agent, rid, _target(cmd, "session/history", None)),
        "session/checkpoints": lambda rid, cmd: session_checkpoints(
            agent, rid, _target(cmd, "session/checkpoints", current)),
        "session/fork": lambda rid, cmd: session_fork(agent, rid, _target(cmd, "session/fork", current),
                                                      cmd.get("checkpoint_id")),
        "model": change_model,
    }
    return handlers


async def _answer_request(handler: Callable[..., Any], kind: str, command: Mapping[str, Any]) -> None:
    request_id = command.get("request_id")
    if not isinstance(request_id, str) or not request_id:
        write_frame({"type": "error", "message": f"{kind} requires request_id"})
        return
    try:
        frame = handler(request_id, command)
        write_frame(await frame if asyncio.iscoroutine(frame) else frame)
    except Exception as exc:
        write_frame({"type": "error", "request_id": request_id, "message": f"{type(exc).__name__}: {exc}"})


# --- runs ----------------------------------------------------------------------------


async def _run_turn(agent: Any, prompt: str, attachments: Sequence[str], effort: str | None) -> None:
    """A model turn, or a slash command's text as one ``text_delta``; then a ``done`` frame."""
    try:
        if effort is not None:
            commands.apply_effort(agent, effort)
        slash = commands.slash_command(agent, prompt)
        if slash is not None:
            if attachments:
                raise ValueError("Slash commands do not accept image attachments")
            result = await commands.execute(agent, slash)
            write_frame({"type": "event", "event": "text_delta", "payload": {"delta": result}})
        else:
            await agent.run(user_content(prompt, attachments))
        write_frame({"type": "done", "status": "completed"})
    except asyncio.CancelledError:
        write_frame({"type": "done", "status": "interrupted"})
    except Exception as exc:
        write_frame({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
        write_frame({"type": "done", "status": "errored"})


async def serve(workspace: Path, model: str | None, session_id: str | None, *, unattended: bool = False,
                client: str = "zeron") -> int:
    load_provider_env(workspace)
    sink = StdioSink()
    try:
        config = ensure_spawn_settings(workspace, overrides={"unattended": True}) if unattended else None
        agent = build_agent(workspace=workspace, model_id=model, session_id=session_id, sink=sink, config=config,
                            client=client)
        commands.load_state(agent)
        sink.fields.bind(agent)
    except Exception as exc:
        write_frame({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
        return 1

    write_frame(ready_frame(agent, workspace, client))
    run: asyncio.Task[Any] | None = None
    running = lambda: run is not None and not run.done()  # noqa: E731
    handlers = _request_handlers(agent, workspace, running)
    while True:
        line = await asyncio.to_thread(sys.stdin.readline)
        if not line:
            if running():
                run.cancel()
                await asyncio.gather(run, return_exceptions=True)
            return 0
        try:
            command = json.loads(line)
        except json.JSONDecodeError:
            write_frame({"type": "error", "message": "invalid JSON command"})
            continue
        if not isinstance(command, dict):
            write_frame({"type": "error", "message": "invalid command: not an object"})
            continue
        kind = command.get("type")
        if kind in handlers:
            await _answer_request(handlers[kind], kind, command)
        elif kind == "answer":
            answer_id = str(command.get("request_id") or "")
            if not agent.harness.submit(Answer(answer_id, str(command.get("value", "")))):
                write_frame({"type": "error", "request_id": answer_id,
                             "message": "answer rejected: no question is waiting on that id"})
        elif kind == "interrupt":
            # A slash command runs outside the harness; cancel its task instead.
            if running() and not agent.harness.submit(Interrupt()):
                run.cancel()
        elif kind == "steer":
            prompt = command.get("prompt")
            if not isinstance(prompt, str) or not prompt.strip():
                write_frame({"type": "error", "message": "prompt is required"})
            elif not agent.harness.submit(UserInput(prompt)):
                write_frame({"type": "error", "message": "steer requires an active run"})
        elif kind == "run" and running():
            write_frame({"type": "error", "message": "run rejected: a run is already active"})
        elif kind == "run":
            prompt, paths, effort = command.get("prompt"), command.get("attachments") or [], command.get("reasoning_effort")
            if not isinstance(prompt, str) or not prompt.strip():
                write_frame({"type": "error", "message": "prompt is required"})
            elif not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
                write_frame({"type": "error", "message": "attachments must be a list of paths"})
            else:
                run = asyncio.create_task(_run_turn(agent, prompt, paths, effort if isinstance(effort, str) else None))
        else:
            write_frame({"type": "error", "message": f"invalid command: {kind}"})


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="symphony stdio")
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--model")
    parser.add_argument("--session-id")
    parser.add_argument("--unattended", action="store_true", help="Auto-approve tools subject to Symphony deny rules")
    parser.add_argument("--client", choices=CLIENTS, default="zeron", help="Host product that owns the sessions")
    args = parser.parse_args(argv)
    sys.stdout = sys.stderr  # Libraries may print diagnostics; stdout belongs to frames.
    return asyncio.run(serve(Path(args.workspace).expanduser().resolve(), args.model, args.session_id,
                             unattended=args.unattended, client=args.client))
