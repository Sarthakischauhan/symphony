"""Subagents: the ``spawn_agent``/``message_agent`` tools and child harness lifecycles.

A child is a ``CoreHarness`` with its own identity that shares the parent's
registry. Foreground children run inside the tool call; background children
run as tasks whose results are injected into the parent's next turn.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Callable, List, Optional, Sequence

from core_ai.content import text_from_content
from core_ai.types import Content, Message

from core_harness.addons import Addon
from core_harness.events import EventSink
from core_harness.types import HarnessCancelled, HarnessLimitExceeded, HarnessResult, Tool, UserInput, \
    current_tool_call_id

if TYPE_CHECKING:
    from core_harness.harness import CoreHarness

STALL_SECONDS = 120.0
STALL_POLL_SECONDS = 5.0
_NON_CHAT_MODELS = ("image", "realtime", "embed", "tts", "transcri")


@dataclass
class ChildConfig:
    """Per-child overrides. Empty fields inherit from the parent."""

    model_id: Optional[str] = None
    max_turns: Optional[int] = None
    sink: Optional[EventSink] = None
    addons: Optional[Sequence[Addon]] = None
    addon_factory: Optional[Callable[["CoreHarness"], Sequence[Addon]]] = None
    system_prompt: Optional[str] = None
    tool_names: Optional[Sequence[str]] = None

    def merge(self, override: "ChildConfig") -> "ChildConfig":
        """Take each field from ``override`` when it is set."""
        return replace(self, **{name: getattr(override, name) for name in self.__dataclass_fields__
                                if getattr(override, name) not in (None, "")})


@dataclass
class ChildIdentity:
    agent_id: str
    parent_id: Optional[str]
    spawn_depth: int
    label: str
    prompt_text: str
    sink: EventSink
    parent_session_id: str
    tool_call_id: str = ""


@dataclass
class ChildTask:
    """A background child: its harness, task, status, and watchdog state."""

    child_id: str
    parent_id: str
    session_id: str
    label: str
    status: str = "running"
    output_text: str = ""
    task: asyncio.Task[None] | None = None
    child: Any = None
    identity: Any = None
    messages: list[Message] = field(default_factory=list)
    started_at: float = 0.0
    finished_at: float = 0.0
    current_tool: str = ""
    last_output_at: float = 0.0
    stalled: bool = False

    def snapshot(self) -> dict[str, Any]:
        elapsed = round((self.finished_at or time.monotonic()) - self.started_at, 1) if self.started_at else 0
        return {
            "child_id": self.child_id, "parent_id": self.parent_id, "session_id": self.session_id,
            "label": self.label, "status": self.status, "output_text": self.output_text,
            "model_id": getattr(self.child, "model_id", ""), "elapsed_seconds": elapsed,
            "current_tool": self.current_tool, "stalled": self.stalled,
        }


# --- lifecycle ----------------------------------------------------------------------


async def announce_child(parent: "CoreHarness", child: "CoreHarness", identity: ChildIdentity) -> None:
    await parent.emit("agent_spawned", {
        "child_id": child.agent_id, "label": identity.label, "prompt": identity.prompt_text,
        "model_id": child.model_id, "depth": child.spawn_depth, "child_session_id": child.session_id,
        "parent_session_id": identity.parent_session_id, "tool_call_id": identity.tool_call_id,
        "max_turns": child.max_turns, "reasoning_effort": child.reasoning_effort,
    })


async def run_child(parent: "CoreHarness", child: "CoreHarness", prompt: Content, *, identity: ChildIdentity,
                    announce: bool = True, conversation: Optional[List[Message]] = None) -> HarnessResult:
    """Run ``child`` to completion; failures come back as ``error:`` output, not exceptions."""
    if announce:
        await announce_child(parent, child, identity)

    async def failed(status: str, message: str, error_type: str) -> None:
        child._last_run_status = status
        await parent.emit("agent_failed", {"child_id": child.agent_id, "label": identity.label,
                                           "message": message, "error_type": error_type})

    child._last_run_status = "running"
    try:
        result = await child.run(prompt, conversation=conversation)
    except asyncio.CancelledError:
        await failed("cancelled", "Child cancelled", "HarnessCancelled")
        raise
    except (HarnessCancelled, HarnessLimitExceeded) as exc:
        kind = type(exc).__name__
        await failed("cancelled" if isinstance(exc, HarnessCancelled) else "failed", str(exc), kind)
        return HarnessResult(output_text=f"error: subagent {kind}: {exc}", messages=[])
    except Exception as exc:
        await failed("failed", str(exc), type(exc).__name__)
        return HarnessResult(output_text=f"error: subagent failed: {exc}", messages=[])
    child._last_run_status = "completed"
    await parent.emit("agent_completed", {"child_id": child.agent_id, "label": identity.label,
                                          "output_text": result.output_text, "usage": result.usage.model_dump()})
    return result


def _post_child_result(parent: "CoreHarness", text: str) -> None:
    parent._child_results.append(Message(role="user", content=text))
    parent._child_result_ready.set()


async def start_child(parent: "CoreHarness", child: "CoreHarness", prompt: Content,
                      identity: ChildIdentity) -> ChildTask:
    record = ChildTask(child.agent_id, parent.agent_id, child.session_id, identity.label,
                       child=child, identity=identity)
    parent.child_tasks[record.child_id] = record
    await announce_child(parent, child, identity)
    await continue_child(parent, record, prompt)
    return record


async def continue_child(parent: "CoreHarness", record: ChildTask, prompt: Content) -> None:
    """Start a run on a background child, keeping its conversation from earlier runs."""
    if record.task is not None and not record.task.done():
        raise ValueError("child is still running")
    now = time.monotonic()
    record.status, record.output_text, record.current_tool, record.stalled = "running", "", "", False
    record.started_at = record.last_output_at = now
    record.finished_at = 0.0

    def observe(event_type: str, payload: dict[str, Any]) -> None:
        if payload.get("agent_id") != record.child_id:
            return
        if event_type in {"tool_execution_started", "tool_execution_output"}:
            record.last_output_at, record.stalled = time.monotonic(), False
            if event_type == "tool_execution_started":
                record.current_tool = str(payload.get("tool_name") or "")
        elif event_type in {"tool_execution_completed", "tool_execution_failed"}:
            record.current_tool, record.stalled = "", False

    async def watch_for_stalls() -> None:
        while True:
            await asyncio.sleep(STALL_POLL_SECONDS)
            silent = time.monotonic() - record.last_output_at
            if record.current_tool == "bash" and not record.stalled and silent >= STALL_SECONDS:
                record.stalled = True
                notice = (f"Subagent {record.label} ({record.child_id}) bash command has produced "
                          f"no output for {STALL_SECONDS:g} seconds.")
                _post_child_result(parent, notice)
                await parent.emit("child_progress", {"child_id": record.child_id, "message": notice,
                                                     **record.snapshot()})

    async def run() -> None:
        unsubscribe = record.child.sink.subscribe(observe)
        watcher = asyncio.create_task(watch_for_stalls())
        try:
            result = await run_child(parent, record.child, prompt, identity=record.identity, announce=False,
                                     conversation=record.messages or None)
            record.messages, record.output_text = result.messages, result.output_text
            record.status = record.child._last_run_status
        except asyncio.CancelledError:
            record.status, record.output_text = "cancelled", "Child cancelled"
            raise
        except Exception as exc:
            record.status, record.output_text = "failed", str(exc)
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
            unsubscribe()
            record.finished_at, record.current_tool = time.monotonic(), ""
            _post_child_result(parent, f"Subagent {record.label} ({record.child_id}) {record.status}.\n"
                                       f"{record.output_text}")

    record.task = asyncio.create_task(run(), name=f"subagent:{record.child_id}")
    await asyncio.sleep(0)


async def wait_for_child_result(parent: "CoreHarness", timeout: float | None) -> None:
    """Wait until any background child finishes or posts a result, or ``timeout`` passes."""
    tasks = {record.task for record in parent.child_tasks.values() if record.task and not record.task.done()}
    if not tasks or parent._child_results:
        return
    waiter = asyncio.create_task(parent._child_result_ready.wait())
    try:
        await asyncio.wait(tasks | {waiter}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


# --- the add-on -----------------------------------------------------------------------

_SPAWN_PARAMETERS = {
    "type": "object",
    "properties": {
        "profile": {"type": "string", "description": "Optional named child profile, if supported by the host. "
                                                     "A profile can set the child's role instructions and model."},
        "background": {"type": "boolean",
                       "description": "true: return a child_id at once and deliver the result in a later turn. "
                                      "false: wait and return the child's final reply in this call."},
        "prompt": {"type": "string", "description": "The complete, self-contained task. The child does not see "
                                                    "your conversation: include the goal, relevant paths and "
                                                    "facts, constraints, and what to return."},
        "label": {"type": "string", "description": "Short name shown in the UI, e.g. 'inspect auth'."},
        "model_id": {"type": "string", "description": "Optional provider:model ID. Leave empty to inherit the "
                                                      "parent model, or use the named profile's model."},
        "max_turns": {"type": "integer", "description": "Optional turn cap. Omit it and the child runs until "
                                                        "the context window stops it."},
    },
    "required": ["prompt"],
    "additionalProperties": False,
}
_MESSAGE_PARAMETERS = {
    "type": "object",
    "properties": {
        "child_id": {"type": "string", "description": "The child_id returned by spawn_agent. Pass an empty "
                                                      "string to list all children and their status."},
        "message": {"type": "string", "description": "Guidance for a running child, or the follow-up task for "
                                                     "a completed one. Ignored when listing."},
    },
    "required": ["child_id"],
    "additionalProperties": False,
}


class SubagentAddon(Addon):
    """Register ``spawn_agent`` (and ``message_agent`` when ``background``).

    ``configure`` is the host's hook: it receives the model's spawn arguments
    and may return a ``ChildConfig``. Children never get these tools.
    """

    name = "subagent"

    def __init__(self, *, exclude_tools: Sequence[str] = ("spawn_agent", "message_agent"),
                 max_turns: Optional[int] = None, configure: Optional[Callable[..., Optional[ChildConfig]]] = None,
                 background: bool = False) -> None:
        self.exclude_tools = exclude_tools
        self.max_turns = max_turns
        self.configure = configure
        self.background = background

    def attach(self, harness: "CoreHarness") -> None:
        harness.register_tool(self.make_spawn_tool(harness))
        if self.background:
            harness.register_tool(self.make_message_tool(harness))

    def child_addons(self, parent: "CoreHarness", config: ChildConfig) -> List[Addon]:
        """``addons`` or ``addon_factory`` replace inheritance; otherwise each parent add-on forks."""
        if config.addons is not None:
            return list(config.addons)
        if config.addon_factory is not None:
            return list(config.addon_factory(parent))
        return [child for addon in parent.addons if (child := addon.fork_for_child(parent)) is not None]

    def build_child(self, parent: "CoreHarness", identity: ChildIdentity, *, config: ChildConfig) -> "CoreHarness":
        """A child has no turn, tool, runtime or token budget unless ``max_turns`` is given."""
        from core_harness.harness import CoreHarness

        allowed = config.tool_names
        tools = [tool for name, tool in parent.tools.items()
                 if name not in self.exclude_tools and (allowed is None or name in allowed)]
        return CoreHarness(
            registry=parent.registry,
            model_id=config.model_id or parent.model_id,
            system_prompt=config.system_prompt or parent.config.subagent_system_prompt,
            config=parent.config.model_copy(update={
                "max_turns": None if config.max_turns is None else max(1, int(config.max_turns)),
                "max_tool_calls": None, "max_runtime_seconds": None, "max_tokens": None,
            }),
            reasoning_effort=parent.reasoning_effort,
            tools=tools,
            sink=identity.sink,
            session_id=identity.agent_id,
            addons=self.child_addons(parent, config),
            agent_id=identity.agent_id,
            parent_id=identity.parent_id,
            spawn_depth=identity.spawn_depth,
        )

    async def spawn(self, parent: "CoreHarness", prompt: Content, *, label: str = "",
                    config: Optional[ChildConfig] = None, background: bool = False) -> HarnessResult:
        config = config or ChildConfig()
        identity = ChildIdentity(
            agent_id=str(uuid.uuid4()), parent_id=parent.agent_id, spawn_depth=parent.spawn_depth + 1, label=label,
            prompt_text=text_from_content(prompt), sink=config.sink or parent.sink,
            parent_session_id=parent._active_session_id or parent.session_id or "",
            tool_call_id=current_tool_call_id.get(),
        )
        child = self.build_child(parent, identity, config=config)
        if background:
            record = await start_child(parent, child, prompt, identity)
            return HarnessResult(output_text=json.dumps(record.snapshot()), messages=[])
        return await run_child(parent, child, prompt, identity=identity)

    def make_spawn_tool(self, harness: "CoreHarness") -> Tool:
        registry = harness.registry
        models = [model.full_id for provider in getattr(registry, "namespaces", lambda: ())()
                  for model in getattr(registry, "models", lambda _provider: ())(provider)
                  if not any(token in model.id for token in _NON_CHAT_MODELS)]
        model_hint = (" Registered models for configured providers (availability depends on your account): "
                      + ", ".join(models) + ".") if models else ""

        async def spawn_agent(prompt: str, label: str = "", model_id: str = "", max_turns: int = 0,
                              background: bool = self.background, profile: str = "") -> str:
            config = ChildConfig(model_id=model_id or None, max_turns=max_turns or None)
            if profile and self.configure is None:
                return "error: named child profiles are not supported by this host"
            if self.configure is not None:
                override = self.configure(prompt=prompt, label=label, model_id=model_id or None,
                                          max_turns=max_turns or None, **({"profile": profile} if profile else {}))
                if override is not None:
                    config = config.merge(override)
            if config.max_turns is None:
                config.max_turns = self.max_turns
            result = await self.spawn(harness, prompt, label=label, config=config, background=background)
            if background or result.output_text.startswith("error:"):
                return result.output_text
            return f"Subagent {label.strip() or 'child'} completed.\n\n{result.output_text}"

        return Tool(spawn_agent, name="spawn_agent", parameters=_SPAWN_PARAMETERS, parallel=True, description=(
            "Delegate one well-scoped subtask to a child agent with its own context window and tools. "
            "Use it for independent work that would flood your context, such as broad research, a review, or a "
            "separate change; spawn several in one turn to run them in parallel. Do not use it for a quick "
            "lookup or edit you can do directly. The child sees only prompt, so make it self-contained, and "
            "its final reply is all you get back. A "
            "background call returns a child_id immediately and its result arrives later; do not poll. Use "
            f"profile for a named role when the host supports it. Background defaults to {self.background}. "
            "Choose a suitable model_id from the registered models, or leave it empty to inherit your model. "
            "Children cannot spawn further agents." + model_hint))

    def make_message_tool(self, harness: "CoreHarness") -> Tool:
        async def message_agent(child_id: str, message: str = "") -> str:
            if not child_id:
                return json.dumps([record.snapshot() for record in harness.child_tasks.values()])
            record = harness.child_tasks.get(child_id)
            if record is None:
                return "error: unknown child"
            if not message.strip():
                return "error: message cannot be empty"
            if record.task is not None and not record.task.done():
                accepted = record.child.submit(UserInput(message))
                return "Message queued" if accepted else "error: child is not accepting input"
            if record.status != "completed":
                return f"error: cannot continue child with status {record.status}"
            await continue_child(harness, record, message)
            return "Child continued"

        return Tool(message_agent, name="message_agent", parameters=_MESSAGE_PARAMETERS, description=(
            "Talk to a child agent started with spawn_agent. Send guidance or a correction to a running child, "
            "or give a completed child a follow-up task so it keeps its context instead of starting over. Pass "
            "an empty child_id to list children as JSON with their status. A failed or cancelled child cannot "
            "be continued; spawn a new one. Do not poll: results arrive automatically."))
