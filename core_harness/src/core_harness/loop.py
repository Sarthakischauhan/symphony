from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from typing import (
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Type,
    TypeVar,
    Union,
)

from core_ai.content import text_from_content
from core_ai.models.pricing import turn_cost
from core_ai.providers.affinity import session_headers
from core_ai.providers.http import RequestTooLargeError, is_retryable, retry_reason_for
from core_ai.registry import ModelRegistry
from core_ai.types import Content, Message, ModelSettings, StreamEvent

from core_harness.addons import HOOKS, Addon, compaction_from_config
from core_harness.approval import (
    ABANDONED,
    APPROVAL_OF,
    INTERRUPTED,
    NOT_RUN,
    Decision,
    close_open_calls,
    fingerprint,
    open_calls,
    require_decisions,
    stale_calls,
    unanswered_calls,
)
from core_harness.children import saved_children
from core_harness.context import (
    TURN_CONTEXT_MARK,
    estimate_completion_tokens,
    estimate_prompt_tokens,
    message_size_breakdown,
    normalize_tool_protocol,
    open_call_ids,
    order_tool_results,
    with_turn_context,
)
from core_harness.events import TERMINAL_RUN_EVENTS, EventSink, event_name, with_ended, with_started
from core_harness.inbox import USER_KIND, Delivery, InboxItem, SessionInbox, inbox_message
from core_harness.mcp_client.tools import McpAddon
from core_harness.output import (
    MAX_OUTPUT_REMINDERS,
    OUTPUT_REMINDER,
    OUTPUT_TOOL_NAME,
    OutputNotProduced,
    OutputTool,
)
from core_harness.persistence import Checkpoint, MemoryPersistence
from core_harness.request_projection import project_images, reduce_request
from core_harness.state import HarnessState
from core_harness.tool_runner import report_interrupted, run_tools
from core_harness.tools import Tool
from core_harness.types import (
    CUT_OFF_REASONS,
    EVENT_SCHEMA_VERSION,
    Answer,
    GuardrailTripped,
    HarnessCancelled,
    HarnessLimitExceeded,
    HarnessResult,
    Interrupt,
    Op,
    PendingToolCall,
    RunLimits,
    SettingsSource,
    ToolCall,
    UsageTotals,
    resolve_harness_config,
)

logger = logging.getLogger(__name__)
AddonT = TypeVar("AddonT", bound=Addon)

BACKGROUND_POLL_SECONDS = 1.0
OUTAGE_FIRST_DELAY = 5.0
OUTAGE_MAX_DELAY = 60.0
CONTINUE_REPLY = (
    "Your last reply was cut off before it finished. If the task is not done, carry on with it now. Otherwise "
    "write the rest of the reply from exactly where it stopped, without repeating what you already wrote."
)
RESTARTED = (
    "The process running you stopped and has been started again. Your work so far is above. If the task is done, "
    "give your final reply. Otherwise carry on from here; don't redo finished work."
)
RECOVERABLE = frozenset({"running", "failed"})


async def _invoke_addon_hook(addon: Addon, hook: str, payload: dict[str, Any]) -> Any:
    if hook == "prepare":
        return await addon.prepare(**payload)
    if hook == "before_run":
        return await addon.before_run(**payload)
    if hook == "before_turn":
        return await addon.before_turn(**payload)
    if hook == "before_tool":
        return await addon.before_tool(**payload)
    if hook == "after_tool":
        return await addon.after_tool(**payload)
    if hook == "before_model":
        return await addon.before_model(**payload)
    if hook == "check_input":
        return await addon.check_input(**payload)
    if hook == "check_output":
        return await addon.check_output(**payload)
    if hook == "after_turn":
        return await addon.after_turn(**payload)
    if hook == "after_run":
        return await addon.after_run(**payload)
    if hook == "on_tool":
        return await addon.on_tool(**payload)
    if hook == "on_compact":
        return await addon.on_compact(**payload)
    raise ValueError(f"unknown addon hook: {hook!r}")


class CoreHarness:
    def __init__(self, *, registry: ModelRegistry, model_id: str, system_prompt: str, config: SettingsSource,
                 reasoning_effort: Optional[str] = None, tools: Optional[List[Tool]] = None,
                 sink: Optional[EventSink] = None, session_id: Optional[str] = None,
                 addons: Optional[Sequence[Addon]] = None, agent_id: Optional[str] = None,
                 parent_id: Optional[str] = None, spawn_depth: int = 0,
                 model_settings: Optional[ModelSettings] = None, output_type: Any = None,
                 mcp_servers: Optional[Mapping[str, Any]] = None,
                 mcp_state_dir: Union[str, Path, None] = None,
                 approver: Optional[Callable[[ToolCall], Awaitable[Decision]]] = None) -> None:
        self.config = config = resolve_harness_config(config)
        self.registry = registry
        self.model_id = model_id
        self.reasoning_effort = reasoning_effort
        self.model_settings = model_settings
        self.system_prompt = system_prompt
        self.sink = sink or EventSink()
        self.persistence = MemoryPersistence()
        self.session_id = session_id
        self._anonymous_session_id = str(uuid.uuid4())
        self.limits = RunLimits(max_turns=config.max_turns, max_tool_calls=config.max_tool_calls,
                                max_runtime_seconds=config.max_runtime_seconds, max_tokens=config.max_tokens,
                                max_cost_usd=config.max_cost_usd)
        self.max_turns = config.max_turns
        self.tool_result_max_chars = config.tool_result_max_chars
        self.context_target_tokens = config.context_target_tokens
        self.agent_id = agent_id or str(uuid.uuid4())
        self.parent_id = parent_id
        self.spawn_depth = spawn_depth
        self.budget_parent: Optional[CoreHarness] = None
        self.approver = approver
        self.spent = UsageTotals()
        self.max_spawn_depth = config.max_spawn_depth
        self.state = HarnessState(context_limits=config.context_limits,
                                  context_warn_threshold=config.context_warn_threshold,
                                  context_compact_ratio=config.context_compact_ratio,
                                  context_target_tokens=config.context_target_tokens)
        self._active_run_id: Optional[str] = None
        self._active_session_id: Optional[str] = None
        self._active_run_started_ts: Optional[float] = None
        self._event_seq = 0
        self.child_tasks: Dict[str, Any] = {}
        self.child_slots = asyncio.Semaphore(config.max_background_children)
        self._restored_sessions: set[str] = set()
        self.inbox = SessionInbox(self)
        self.run_prompt = ""
        self._run_task: Optional[asyncio.Task[Any]] = None
        self._run: Optional[_Run] = None
        self._interrupt_reason: Optional[str] = None
        self._last_run_status = "idle"
        self.addons: List[Addon] = []
        self.tools: Dict[str, Tool] = {}
        self.unlisted_tools: frozenset[str] = frozenset()
        for tool in tools or []:
            self.register_tool(tool)
        self.output = None if output_type is None else OutputTool(output_type)
        if self.output is not None:
            self.register_tool(self.output)
        for addon in addons or []:
            self.register_addon(addon)
        if mcp_servers:
            self.register_addon(McpAddon(mcp_servers, state_dir=mcp_state_dir))
        if self.state.compactor is None:
            compaction_from_config(config).attach(self)

    async def aclose(self) -> None:
        """Stop child agents and release add-on resources such as MCP connections."""
        await self.shutdown_children()
        for addon in self.addons:
            await addon.aclose()

    async def __aenter__(self) -> "CoreHarness":
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.aclose()

    def register_tool(self, tool: Tool) -> None:
        if tool.name in self.tools:
            raise ValueError(f"duplicate tool name: {tool.name!r}")
        self.tools[tool.name] = tool

    def unregister_tool(self, name: str) -> Optional[Tool]:
        return self.tools.pop(name, None)

    def tool_schemas(self) -> List[Dict[str, Any]]:
        """The tools the model is sent. ``unlisted_tools`` are left out, but can still be called by name."""
        return [tool.get_schema() for name, tool in self.tools.items() if name not in self.unlisted_tools]

    def set_compact_ratio(self, ratio: Optional[float]) -> None:
        """Compact at this share of the context window from now on; ``None`` never does. New subagents follow it."""
        self.config = self.config.model_copy(update={"context_compact_ratio": ratio})
        self.state.context_compact_ratio = ratio

    async def ask(self, messages: List[Message], instruction: str) -> str:
        """Ask the model one more thing about ``messages`` without adding to them.

        The request is a normal turn with ``instruction`` at the end, so it reads the
        conversation from the prompt cache. No tool runs: a reply that calls one is "".
        """
        run = self._run
        if run is None:
            run = _Run(self, self.current_session_id)
            run.load_tools()
        return await run.ask(messages, instruction)

    def register_addon(self, addon: Addon) -> None:
        if any(existing.name == addon.name for existing in self.addons):
            raise ValueError(f"duplicate addon name: {addon.name!r}")
        addon.attach(self)
        self.addons.append(addon)
        self.addons.sort(key=lambda item: item.priority)

    def unregister_addon(self, name: str) -> Optional[Addon]:
        for index, existing in enumerate(self.addons):
            if existing.name == name:
                removed = self.addons.pop(index)
                removed.detach(self)
                return removed
        return None

    async def unmount_addon(self, name: str) -> Optional[Addon]:
        removed = self.unregister_addon(name)
        if removed is not None:
            await removed.aclose()
        return removed

    def effective_system_prompt(self) -> str:
        sections = [text.strip() for addon in self.addons for text in addon.prompt_sections(self) if text.strip()]
        if not sections:
            return self.system_prompt
        base = self.system_prompt.rstrip()
        joined = "\n\n".join([base, *sections]) if base else "\n\n".join(sections)
        return joined + ("\n" if self.system_prompt.endswith("\n") else "")

    def find_addon(self, kind: Type[AddonT]) -> Optional[AddonT]:
        return next((addon for addon in self.addons if isinstance(addon, kind)), None)

    async def notify_addons(self, hook: str, **payload: Any) -> Any:
        if hook not in HOOKS:
            raise ValueError(f"unknown addon hook: {hook!r}")
        replaced = None
        for addon in tuple(self.addons):
            try:
                outcome = await _invoke_addon_hook(addon, hook, payload)
            except Exception as exc:
                if addon.fail_closed:
                    raise
                logger.warning("addon %s hook %s failed", addon.name, hook, exc_info=True)
                addon.on_hook_error(hook, exc)
                continue
            if hook in ("before_tool", "check_input", "check_output") and outcome:
                return outcome
            if hook == "after_tool" and outcome is not None:
                if isinstance(outcome, str):
                    outcome = payload["result"].model_copy(update={"content": outcome})
                replaced = payload["result"] = outcome
        return replaced

    async def emit(self, event_type: Any, payload: Optional[Dict[str, Any]] = None) -> None:
        if self._active_run_id is None:
            self._active_run_id, self._event_seq = str(uuid.uuid4()), 0
        self._active_session_id = self._active_session_id or self.session_id or self._anonymous_session_id
        self._event_seq += 1
        name, now = event_name(event_type), time.time()
        stamped = {**(payload or {}), "run_id": self._active_run_id, "session_id": self._active_session_id,
                   "seq": self._event_seq, "ts": now, "schema_version": EVENT_SCHEMA_VERSION,
                   "agent_id": self.agent_id, "parent_id": self.parent_id}
        if name == "run_started":
            self._active_run_started_ts = now
            stamped.setdefault("started_at", now)
        elif name in TERMINAL_RUN_EVENTS:
            stamped.setdefault("ended_at", now)
            if self._active_run_started_ts is not None:
                stamped.setdefault("duration_ms", max(0, round((now - self._active_run_started_ts) * 1000)))
                stamped.setdefault("elapsed_seconds", stamped["duration_ms"] / 1000.0)
        await self.persistence.append_event(event_type=name, payload=stamped)
        await self.sink.emit(name, stamped)

    def submit(self, op: Op) -> bool:
        if isinstance(op, Answer):
            return self.sink.interaction.answer(op.request_id, op.value)
        task = self._run_task
        if task is None or task.done():
            return False
        if isinstance(op, Interrupt):
            if self._interrupt_reason is None:
                self._interrupt_reason = op.reason
                task.cancel()
            return True
        raise TypeError(f"unknown op: {type(op).__name__}")

    async def send(self, content: Content, *, delivery: Delivery = "steer", wake: bool = True,
                   payload: Optional[Dict[str, Any]] = None) -> InboxItem:
        if wake and not self.running:
            self.inbox.unpause()
        result = await self.inbox.post(InboxItem(
            session_id=self.current_session_id, kind=USER_KIND, origin="user", content=content, delivery=delivery,
            wake=wake, payload=payload or {}))
        return result.item

    @property
    def running(self) -> bool:
        return self._run_task is not None and not self._run_task.done()

    @property
    def current_session_id(self) -> str:
        return (self._active_session_id if self.running else None) or self.session_id or self._anonymous_session_id

    async def spawn(self, prompt: Content, *, label: str = "", child_config: Any = None) -> HarnessResult:
        from core_harness.subagents import SubagentAddon

        addon = self.find_addon(SubagentAddon)
        if addon is None:
            raise RuntimeError("spawn requires a registered SubagentAddon")
        return await addon.spawn(self, prompt, label=label, config=child_config)

    async def shutdown_children(self) -> None:
        tasks = [record.task for record in self.child_tasks.values() if record.task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def run(self, user_input: Optional[Content] = None, *, conversation: Optional[List[Message]] = None,
                  session_id: Optional[str] = None) -> HarnessResult:
        return await self._drive(session_id, lambda run: run.execute(user_input, conversation))

    async def resume(self, approvals: Mapping[str, Decision], *, session_id: Optional[str] = None) -> HarnessResult:
        """Answer the calls a paused session is waiting on, then continue it.

        Works from the stored conversation, so another process with the same
        store and tools can do it. ``approvals`` maps each call id to ``True``,
        ``False``, or a reason for denying.
        """
        return await self._drive(session_id, lambda run: run.resume(approvals))

    async def recover(self, *, session_id: Optional[str] = None) -> HarnessResult:
        """Continue a run that a stopped process left unfinished, without a new user message.

        Works from the stored conversation and checkpoint. Calls that were running are
        reported to the model as interrupted, or run again when their tool is
        ``replay_safe``. Background subagents that were running continue too.
        """
        return await self._drive(session_id, lambda run: run.recover())

    async def restore_children(self, session_id: str, *, restart: bool) -> None:
        """Bring back the subagents an earlier process saved for this session, once per session."""
        from core_harness.subagents import SubagentAddon

        addon = self.find_addon(SubagentAddon)
        if addon is None or session_id in self._restored_sessions:
            return
        self._restored_sessions.add(session_id)
        checkpoint = await self.persistence.load_checkpoint(session_id=session_id)
        rows = checkpoint.metadata.get("children") if checkpoint is not None else None
        if rows:
            await addon.restore(self, rows, session_id=session_id, restart=restart)

    async def _drive(self, session_id: Optional[str],
                     start: Callable[["_Run"], Awaitable[HarnessResult]]) -> HarnessResult:
        if self.running:
            raise RuntimeError("this harness already has an active run")
        session = session_id or self.current_session_id
        self._run_task, self._active_session_id = asyncio.current_task(), session
        self._interrupt_reason = None
        status = "failed"
        try:
            self._run = _Run(self, session)
            result = await start(self._run)
            status = "paused" if result.approvals else "completed"
            return result
        except HarnessCancelled:
            status = "cancelled"
            raise
        except HarnessLimitExceeded:
            status = "limit_exceeded"
            raise
        finally:
            self._run_task = self._run = None
            await self.inbox.end_run(session, status)

    async def fork_session(self, session_id: Optional[str] = None) -> str:
        """Copy a session's conversation into a new session and return its id."""
        source = session_id or self.current_session_id
        if self.running and source == self.current_session_id:
            raise RuntimeError(f"cannot fork session {source!r} while it is running")
        messages = await self.persistence.load_conversation(session_id=source)
        if not messages:
            raise ValueError(f"no conversation to fork for session {source!r}")
        forked = str(uuid.uuid4())
        await self.persistence.save_conversation(session_id=forked, messages=messages)
        return forked

    async def _initial_messages(self, session_id: str, user_input: Optional[Content],
                                conversation: Optional[List[Message]], opening: Optional[InboxItem]) -> List[Message]:
        prior = conversation
        if prior is None:
            prior = await self.persistence.load_conversation(session_id=session_id)
        prior = list(prior or [])
        if open_call_ids(prior):
            checkpoint = await self.persistence.load_checkpoint(session_id=session_id)
            crashed = checkpoint is not None and checkpoint.status == "running"
            prior = close_open_calls(prior, lambda _: INTERRUPTED if crashed else ABANDONED)
        prior = normalize_tool_protocol(prior)
        history = [message for message in prior if message.role != "system"]
        messages = [Message(role="system", content=self.effective_system_prompt()), *history]
        if user_input is not None:
            self.state.add_user_message(messages, user_input, message_id=opening.id if opening else None)
        return messages


@dataclass
class StreamedTurn:
    assistant_text: str = ""
    reasoning_texts: Dict[int, str] = field(default_factory=dict)
    provider_state: Optional[Dict[str, Any]] = None
    pending_calls: Dict[int, PendingToolCall] = field(default_factory=dict)
    saw_usage: bool = False
    saw_done: bool = False
    incomplete_reason: Optional[str] = None
    interruption: Optional[str] = None
    attempt_usage: UsageTotals = field(default_factory=UsageTotals)
    budget_tokens: int = 0
    estimated_message_tokens: int = 0

    @property
    def started(self) -> bool:
        return bool(self.assistant_text or self.reasoning_texts or self.pending_calls)

    async def fold(self, event: StreamEvent, *, turn: int, usage: UsageTotals,
                   emit: Callable[..., Awaitable[None]], model_id: str = "") -> None:
        kind = event.type
        if kind == "text_delta" and event.delta:
            self.reasoning_texts.clear()
            self.assistant_text += event.delta
            await emit("text_delta", {"turn": turn, "delta": event.delta})
        elif kind == "reasoning_delta" and event.delta:
            index = event.content_index
            text = self.reasoning_texts[index] = self.reasoning_texts.get(index, "") + event.delta
            await emit("reasoning_delta", {"turn": turn, "summary_index": index, "delta": event.delta, "text": text})
        elif kind in {"toolcall_start", "toolcall_delta", "toolcall_arguments"}:
            await self._fold_toolcall(event, turn=turn, emit=emit)
        elif kind == "provider_state":
            self.provider_state = event.provider_state
        elif kind == "retry":
            await self._fold_retry(event, turn=turn, usage=usage, emit=emit)
        elif kind == "incomplete":
            self.incomplete_reason = event.incomplete_reason or "incomplete"
        elif kind == "done":
            self.saw_done = True
            self.interruption = None
        elif kind == "usage":
            await self._fold_usage(event, turn=turn, usage=usage, emit=emit, model_id=model_id)

    async def _fold_toolcall(self, event: StreamEvent, *, turn: int, emit: Callable[..., Awaitable[None]]) -> None:
        if event.type == "toolcall_start":
            self.reasoning_texts.clear()
            pending = self._pending_call(event, turn)
            if event.tool_call_id:
                pending.id = event.tool_call_id
            pending.name = event.tool_name or pending.name
            pending.metadata.update(event.tool_call_metadata or {})
            await emit("tool_call_started", {"turn": turn, "tool_call_id": pending.id, "tool_name": pending.name})
        elif event.type == "toolcall_delta" and event.delta:
            pending = self._pending_call(event, turn)
            pending.arguments_json += event.delta
            await emit("tool_call_delta", {"turn": turn, "tool_call_id": pending.id, "delta": event.delta})
        elif event.type == "toolcall_arguments" and event.delta is not None:
            pending = self._pending_call(event, turn)
            pending.arguments_json = event.delta
            await emit("tool_call_arguments", {"turn": turn, "tool_call_id": pending.id, "arguments": event.delta})

    def reset(self, usage: UsageTotals) -> None:
        """Forget an attempt that is about to be replaced, including what it added to ``usage``."""
        usage.add(self.attempt_usage, -1)
        self.assistant_text, self.saw_usage, self.saw_done = "", False, False
        self.incomplete_reason = self.interruption = None
        self.reasoning_texts.clear()
        self.pending_calls.clear()
        self.provider_state = None
        self.attempt_usage = UsageTotals()
        self.budget_tokens = self.estimated_message_tokens

    async def _fold_retry(self, event: StreamEvent, *, turn: int, usage: UsageTotals,
                          emit: Callable[..., Awaitable[None]]) -> None:
        if event.retry_resets_stream:
            self.reset(usage)
        await emit("model_retry_scheduled", {"turn": turn, "retry_after": event.retry_after or 0.0,
                                             "attempt": event.retry_attempt or 1,
                                             "reason": event.retry_reason or "rate_limit",
                                             "resets_stream": event.retry_resets_stream})

    async def _fold_usage(self, event: StreamEvent, *, turn: int, usage: UsageTotals,
                          emit: Callable[..., Awaitable[None]], model_id: str) -> None:
        attempt = UsageTotals(prompt_tokens=event.prompt_tokens or 0, completion_tokens=event.completion_tokens or 0,
                              reasoning_tokens=event.reasoning_tokens or 0, total_tokens=event.total_tokens or 0,
                              cache_read_tokens=event.cache_read_tokens or 0,
                              cache_write_tokens=event.cache_write_tokens or 0)
        attempt.cost_usd = turn_cost(model_id, input_tokens=attempt.prompt_tokens,
                                     output_tokens=attempt.completion_tokens,
                                     cache_read_tokens=attempt.cache_read_tokens,
                                     cache_write_tokens=attempt.cache_write_tokens,
                                     cache_write_1h_tokens=event.cache_write_1h_tokens or 0)
        usage.add(attempt)
        self.attempt_usage.add(attempt)
        self.saw_usage = True
        self.budget_tokens = event.prompt_tokens or usage.total_tokens
        await emit("usage", {"turn": turn, **attempt.model_dump(), "cumulative_tokens": usage.total_tokens,
                             "estimated": False, "cache_read_tokens": event.cache_read_tokens,
                             "cache_write_tokens": event.cache_write_tokens, "model_id": model_id,
                             "session_cost": attempt.cost_usd})

    def _pending_call(self, event: StreamEvent, turn: int) -> PendingToolCall:
        pending = self.pending_calls.get(event.content_index)
        if pending is None:
            pending = self.pending_calls[event.content_index] = PendingToolCall(
                id=event.tool_call_id or f"toolcall-{turn}-{event.content_index}",
                metadata=dict(event.tool_call_metadata or {}) if event.type == "toolcall_start" else {})
        elif event.tool_call_id and pending.id.startswith("toolcall-"):
            pending.id = event.tool_call_id
        return pending


async def dispatch_stream_event(event: StreamEvent, *, turn: int, usage: UsageTotals, streamed: StreamedTurn,
                                emit: Callable[..., Awaitable[None]], model_id: str = "") -> None:
    await streamed.fold(event, turn=turn, usage=usage, emit=emit, model_id=model_id)


def build_tool_calls(pending_calls: Dict[int, PendingToolCall]) -> List[ToolCall]:
    calls = []
    for pending in pending_calls.values():
        arguments: Dict[str, Any] = {}
        error = None
        if pending.arguments_json.strip():
            try:
                arguments = json.loads(pending.arguments_json)
            except json.JSONDecodeError as exc:
                error = f"Invalid tool arguments: {pending.arguments_json} ({exc})"
            else:
                if not isinstance(arguments, dict):
                    arguments, error = {}, "Tool arguments must decode to a JSON object."
        call = ToolCall(id=pending.id, name=pending.name or "unknown_tool", arguments=arguments or {},
                        metadata=dict(pending.metadata))
        if error:
            call.result_status = "error"
            call.arguments["_decode_error"] = error
        calls.append(call)
    return calls


class _Run:
    def __init__(self, harness: CoreHarness, session_id: str) -> None:
        self.h = harness
        self.session_id = session_id
        self.run_id = str(uuid.uuid4())
        self.started = time.monotonic()
        limit = harness.limits.max_runtime_seconds
        self.deadline = None if limit is None else self.started + limit
        self.messages: List[Message] = []
        self.usage = UsageTotals()
        self.turn = 0
        self.context_limit: Optional[int] = None
        self.context_left: Optional[int] = None
        self.tool_calls: List[ToolCall] = []
        self.tools_started = 0
        self.tool_schemas: List[Dict[str, Any]] = []
        self.disabled_tools: frozenset[str] = frozenset()
        self.decisions: Mapping[str, Decision] = {}
        self.pending: List[ToolCall] = []
        self.started_calls: Dict[str, ToolCall] = {}
        self.refused: set[str] = set()
        self.restarts = 0
        self.first_turn = 0
        self.saving = asyncio.Lock()
        self.stop_reason = "completed"
        self.model_id = harness.model_id

    async def execute(self, user_input: Optional[Content], conversation: Optional[List[Message]]) -> HarnessResult:
        opening = await self.h.inbox.open(self.session_id) if user_input is None else None
        if opening is not None:
            user_input = opening.content
        elif user_input is None and not await self.h.inbox.has_waking(self.session_id):
            return HarnessResult(output_text="", messages=[])
        started_at = await self._load(user_input, conversation, opening)
        if self.h.output is not None:
            self.h.output.clear()
        self.h.spent = UsageTotals()
        try:
            await self._begin_run(user_input, opening, started_at)
            return await self._run_turns()
        except (asyncio.CancelledError, Exception) as exc:
            await self._handle_run_error(exc)
            raise

    async def resume(self, approvals: Mapping[str, Decision]) -> HarnessResult:
        h = self.h
        stored = await h.persistence.load_conversation(session_id=self.session_id)
        calls = unanswered_calls(stored)
        if not calls:
            raise ValueError(f"session {self.session_id!r} is not waiting for approval")
        h._active_run_id = self.run_id
        h._active_run_started_ts, h._event_seq = None, 0
        await h.inbox.begin_run(self.session_id, automatic=False)
        await h.notify_addons("prepare", emit=h.emit)
        if stale := stale_calls(calls, h.tools, approvals):
            raise ValueError(f"approved tool is missing or changed: {', '.join(stale)}; the session is still paused")
        require_decisions([call for call in calls if self.needs_approval(call)], approvals)
        history = [message for message in normalize_tool_protocol(stored[:-1]) if message.role != "system"]
        self.messages = [Message(role="system", content=h.system_prompt), *history, stored[-1]]
        self.decisions = approvals
        if h.output is not None:
            h.output.clear()
        try:
            await self._begin_run(None, None, time.time(), origin="resume")
            self.tool_calls.extend(calls)
            await run_tools(self, calls)
            await self.persist("running")
            if h.output is not None:
                self.void_failed_output(calls)
                if h.output.done and not await h.inbox.has_waking(self.session_id):
                    sizes = message_size_breakdown(self.messages)
                    return await self.complete(h.output.text(), sum(item["tokens"] for item in sizes), sizes)
            return await self._run_turns()
        except (asyncio.CancelledError, Exception) as exc:
            await self._handle_run_error(exc)
            raise

    async def recover(self) -> HarnessResult:
        h = self.h
        checkpoint = await h.persistence.load_checkpoint(session_id=self.session_id)
        stored = await h.persistence.load_conversation(session_id=self.session_id)
        if checkpoint is None or checkpoint.status not in RECOVERABLE or not stored:
            raise ValueError(f"session {self.session_id!r} has no unfinished run to recover")
        self.restarts = int(checkpoint.metadata.get("restarts") or 0) + 1
        h._active_run_id = self.run_id
        h._active_run_started_ts, h._event_seq = None, 0
        await h.inbox.begin_run(self.session_id, automatic=False)
        await h.notify_addons("prepare", emit=h.emit)
        self.usage = checkpoint.usage.model_copy(deep=True)
        h.spent = checkpoint.usage.model_copy(deep=True)
        history = [message for message in stored if message.role != "system"]
        repeat = [call for call in open_calls(history) if self.can_repeat(call)]
        kept = normalize_tool_protocol(close_open_calls(history, lambda _: INTERRUPTED))
        again = {call.id for call in repeat}
        asked = max((i for i, message in enumerate(kept) if message.role == "assistant"), default=0)
        self.messages = [Message(role="system", content=h.system_prompt), *(
            message for i, message in enumerate(kept) if i < asked or message.tool_call_id not in again)]
        last = self.messages[-1]
        if last.role == "assistant" and not repeat:
            self.messages.append(Message(role="user", content=f"{TURN_CONTEXT_MARK}\n\n{RESTARTED}"))
        self.first_turn = checkpoint.turn + (last.role != "user")
        if h.output is not None:
            h.output.clear()
        try:
            await self._begin_run(None, None, time.time(), origin="recovery")
            if self.restarts > h.config.max_restarts:
                raise HarnessLimitExceeded("max_restarts", float(self.restarts), float(h.config.max_restarts),
                                           f"Run stopped {self.restarts} times in a row without finishing a turn")
            if repeat:
                self.tool_calls.extend(repeat)
                await run_tools(self, repeat)
                order_tool_results(self.messages)
                await self.persist("running")
            return await self._run_turns()
        except (asyncio.CancelledError, Exception) as exc:
            await self._handle_run_error(exc)
            raise

    def can_repeat(self, call: ToolCall) -> bool:
        tool = self.h.tools.get(call.name)
        return (tool is not None and tool.replay_safe and tool.is_enabled()
                and "_decode_error" not in call.arguments and not tool.needs_approval(call.arguments))

    def needs_approval(self, call: ToolCall) -> bool:
        tool = self.h.tools.get(call.name)
        return tool is not None and "_decode_error" not in call.arguments and tool.needs_approval(call.arguments)

    async def _load(self, user_input: Optional[Content], conversation: Optional[List[Message]],
                    opening: Optional[InboxItem]) -> float:
        h = self.h
        h._active_run_id = self.run_id
        h._active_run_started_ts, h._event_seq = None, 0
        await h.inbox.begin_run(self.session_id, automatic=user_input is None)
        started_at = time.time()
        self.messages = await h._initial_messages(self.session_id, user_input, conversation, opening)
        return started_at

    async def _begin_run(self, user_input: Optional[Content], opening: Optional[InboxItem],
                         started_at: float, *, origin: str = "") -> None:
        h = self.h
        h.run_prompt = "" if user_input is None else text_from_content(user_input)
        await h.emit("run_started", with_started({
            "model_id": h.model_id, "tool_names": list(h.tools), "prompt": h.run_prompt,
            "origin": origin or ("automated" if user_input is None else "user"),
            **({"input": {"inbox_id": opening.id, "content": opening.content, "payload": dict(opening.payload)}}
               if opening else {})}, at=started_at))
        if origin not in {"resume", "recovery"}:
            await h.notify_addons("prepare", emit=h.emit)
        await h.notify_addons("before_run", messages=self.messages, emit=h.emit)
        if user_input is not None:
            await self.check_input(user_input, opening)
        self.context_limit = h.state.context_limit(h.model_id)
        self.load_tools()
        h.state.settled_tokens = 0
        await h.restore_children(self.session_id, restart=origin == "recovery")
        await self.persist("running")

    def load_tools(self) -> None:
        self.disabled_tools = frozenset(name for name, tool in self.h.tools.items() if not tool.is_enabled())
        self.tool_schemas = [schema for schema in self.h.tool_schemas() if schema["name"] not in self.disabled_tools]

    async def _run_turns(self) -> HarnessResult:
        h = self.h
        answer: Optional[Tuple[str, int, List[Dict[str, Any]]]] = None
        reminders = cut_offs = 0
        earlier_text = ""
        for self.turn in count(self.first_turn) if h.max_turns is None else range(self.first_turn, h.max_turns):
            if h._interrupt_reason is not None:
                raise asyncio.CancelledError(h._interrupt_reason)
            self.check_limit("max_runtime_seconds", time.monotonic() - self.started)
            self.check_budget()
            arrived = await h.inbox.deliver(self.session_id)
            if answer is not None and not arrived:
                self.turn -= 1
                return await self.complete(*answer)
            await self.inject(arrived)
            if arrived and h.output is not None:
                h.output.clear()
            context: Dict[str, str] = {}
            await h.notify_addons("before_turn", turn=self.turn, messages=self.messages, context=context)
            text, calls, budget, sizes = await self.model_turn(context)
            self.restarts = 0
            await h.notify_addons("after_turn", turn=self.turn, messages=self.messages,
                                  had_tool_calls=bool(calls))
            self.tool_calls.extend(calls)
            self.check_limit("max_tool_calls", len(self.tool_calls))
            self.check_budget()
            if self.pending:
                return await self.pause(text)
            if calls:
                cut_offs, earlier_text = 0, ""
            elif self.can_continue_reply(cut_offs):
                cut_offs, earlier_text, answer = cut_offs + 1, earlier_text + text, None
                self.continue_reply()
                await self.persist("running")
                continue
            answer = None if calls else (earlier_text + text, budget, sizes)
            if h.output is not None:
                rejected = self.void_failed_output(calls)
                answer = (h.output.text(), budget, sizes) if h.output.done else None
                if answer is None and (not calls or rejected):
                    reminders += 1
                    self.remind(reminders, rejected)
            if answer is not None:
                await self.wait_for_background()
                if not await h.inbox.has_waking(self.session_id):
                    return await self.complete(*answer)
            cut_offs, earlier_text = 0, ""
            await self.persist("running")
        if answer is not None:
            return await self.complete(*answer)
        raise HarnessLimitExceeded("max_turns", float(h.max_turns), float(h.max_turns),
                                   f"Harness exceeded max_turns={h.max_turns}")

    def can_continue_reply(self, cut_offs: int) -> bool:
        """Whether the reply that just ended was cut off and the model should pick it up again."""
        h = self.h
        turns_left = h.max_turns is None or self.turn + 1 < h.max_turns
        return (h.output is None and turns_left and self.stop_reason in CUT_OFF_REASONS
                and cut_offs < (h.config.max_reply_continuations or 0))

    def continue_reply(self) -> None:
        """Ask for the rest of a cut-off reply, making room first if the window is what ran out."""
        if self.stop_reason == "context_window_exceeded":
            size = estimate_prompt_tokens(self.messages)
            self.context_limit = self.h.state.lower_context_limit(str(self.model_id), size)
            self.context_left = 0
        last = self.messages[-1]
        if not text_from_content(last.content) and last.provider_state is None:
            self.messages.pop()
        self.messages.append(Message(role="user", content=f"{TURN_CONTEXT_MARK}\n\n{CONTINUE_REPLY}"))

    async def wait_for_background(self) -> None:
        """Hold the run open until background work has something to say, or none is left."""
        h = self.h
        if not h.config.wait_for_background:
            return
        announced: List[str] = []
        while not await h.inbox.has_waking(self.session_id):
            running = {record.child_id: record.task for record in h.child_tasks.values()
                       if record.wake and record.task is not None and not record.task.done()}
            if not running:
                return
            self.check_limit("max_runtime_seconds", time.monotonic() - self.started)
            self.check_budget()
            if sorted(running) != announced:
                announced = sorted(running)
                await self.persist("running")
                await h.emit("waiting_for_children", {"turn": self.turn, "child_ids": announced})
            await asyncio.wait(running.values(), timeout=BACKGROUND_POLL_SECONDS, return_when=asyncio.FIRST_COMPLETED)

    def partial_result(self) -> HarnessResult:
        text = next((text_from_content(message.content) for message in reversed(self.messages)
                     if message.role == "assistant" and message.content), "")
        return HarnessResult(output_text=text, messages=self.messages, tool_calls=self.tool_calls, usage=self.usage,
                             context_limit=self.context_limit, context_left=self.context_left, stop_reason="limit")

    def check_budget(self) -> None:
        """Check this run's budget and that of every run that spawned it."""
        owner: Optional[CoreHarness] = self.h
        while owner is not None:
            self.check_limit("max_tokens", owner.spent.total_tokens, owner.limits)
            self.check_limit("max_cost_usd", owner.spent.cost_usd, owner.limits)
            owner = owner.budget_parent

    def charge(self, usage: UsageTotals) -> None:
        owner: Optional[CoreHarness] = self.h
        while owner is not None:
            owner.spent.add(usage)
            owner = owner.budget_parent

    async def pause(self, text: str) -> HarnessResult:
        """Stop with no call of this turn run, so ``resume`` can run them all."""
        h = self.h
        self.stop_reason = "approval_required"
        await self.persist("paused")
        await h.emit("run_completed", with_ended({
            "turn": self.turn, "output_text": text, "usage": self.usage.model_dump(), "stop_reason": self.stop_reason,
            "approvals": [{"tool_call_id": call.id, "tool_name": call.name, "arguments": call.arguments}
                          for call in self.pending]}, self.started))
        await self.summary("paused")
        return HarnessResult(output_text=text, messages=self.messages, tool_calls=self.tool_calls, usage=self.usage,
                             context_limit=self.context_limit, context_left=self.context_left,
                             stop_reason=self.stop_reason, approvals=self.pending)

    def void_failed_output(self, calls: List[ToolCall]) -> bool:
        """A failed ``final_output`` voids an earlier value from the same turn."""
        failed = any(call.name == OUTPUT_TOOL_NAME and call.result_status != "success" for call in calls)
        if failed:
            self.h.output.clear()
        return failed

    def remind(self, reminders: int, rejected: bool) -> None:
        if reminders > MAX_OUTPUT_REMINDERS:
            raise OutputNotProduced(f"Model never made a valid {OUTPUT_TOOL_NAME} call")
        if not rejected:  # a rejected call already has its error in history
            self.h.state.add_user_message(self.messages, OUTPUT_REMINDER)

    async def _handle_run_error(self, exc: BaseException) -> None:
        if isinstance(exc, asyncio.CancelledError):
            task = asyncio.current_task()
            if task is not None:
                task.uncancel()
            reason = self.h._interrupt_reason or "cancelled"
            await self.stop("run_cancelled", "cancelled", "cancelled", {"reason": reason})
            raise HarnessCancelled(reason) from None
        if isinstance(exc, HarnessCancelled):
            await self.stop("run_cancelled", "cancelled", "cancelled", {"reason": str(exc)})
            return
        if isinstance(exc, HarnessLimitExceeded):
            exc.result = self.partial_result()
            await self.stop("run_limit_exceeded", "limit_exceeded", "failed",
                            {"limit": exc.limit, "value": exc.value, "max": exc.maximum, "message": str(exc)},
                            persisted={"limit": exc.limit, "message": str(exc)})
            return
        error = {"error_type": type(exc).__name__, "message": str(exc)}
        await self.stop("run_failed", "failed", "failed", error, keep_children=True)

    async def check_input(self, content: Content, item: Optional[InboxItem] = None) -> None:
        reason = await self.h.notify_addons("check_input", content=content)
        if reason:
            if item is not None:
                self.refused.add(item.id)
            self.messages.pop()
            raise GuardrailTripped("input", str(reason))

    async def check_output(self, text: str) -> None:
        reason = await self.h.notify_addons("check_output", output_text=text)
        if not reason:
            return
        last = max(i for i, message in enumerate(self.messages) if message.role == "assistant")
        del self.messages[last:]
        raise GuardrailTripped("output", str(reason))

    async def complete(self, text: str, budget: int, sizes: List[Dict[str, Any]]) -> HarnessResult:
        h = self.h
        await self.check_output(text)
        await self.persist("completed", output_text=text, stop_reason=self.stop_reason)
        context = {"context_limit": self.context_limit, "tokens_used": budget, "context_left": self.context_left,
                   "utilization": budget / self.context_limit if self.context_limit else None, "message_sizes": sizes}
        await h.emit("run_completed", with_ended({"turn": self.turn, "output_text": text,
                                                  "usage": self.usage.model_dump(), "context": context,
                                                  "stop_reason": self.stop_reason}, self.started))
        await self.summary("completed")
        result = HarnessResult(output_text=text, messages=self.messages, tool_calls=self.tool_calls, usage=self.usage,
                               context_limit=self.context_limit, context_left=self.context_left,
                               stop_reason=self.stop_reason,
                               output=None if h.output is None else h.output.value)
        try:
            await h.notify_addons("after_run", task=h.run_prompt, result=result, messages=self.messages, emit=h.emit)
        except Exception:
            logger.exception("after_run addon failed; completed run is unaffected")
        return result

    async def stop(self, event: str, summary: str, status: str, details: Dict[str, Any],
                   persisted: Optional[Dict[str, Any]] = None, keep_children: bool = False) -> None:
        if not keep_children:
            await self.h.shutdown_children()
        await self.close_calls()
        await self.h.emit(event, with_ended({"turn": self.turn, **details}, self.started))
        await self.summary(summary)
        await self.persist(status, **(details if persisted is None else persisted))

    async def close_calls(self) -> None:
        """Give every call this run leaves behind a result, so the model knows what happened to it."""
        interrupted = [call_id for call_id in open_call_ids(self.messages) if call_id in self.started_calls]
        self.messages[:] = close_open_calls(
            self.messages, lambda call_id: INTERRUPTED if call_id in self.started_calls else NOT_RUN)
        for call_id in interrupted:
            await report_interrupted(self, self.started_calls[call_id])

    async def summary(self, status: str) -> None:
        await self.h.emit("run_summary", with_ended({"label": "summary so far", "summary": "", "status": status,
                                                     "turn": self.turn}, self.started))

    async def persist(self, status: str, **metadata: Any) -> None:
        store = self.h.persistence
        if self.restarts:
            metadata["restarts"] = self.restarts
        async with self.saving:
            messages = list(self.messages)
            if children := saved_children(self.h, self.session_id):
                metadata["children"] = children
            await store.save_conversation(session_id=self.session_id, messages=messages)
            await store.save_checkpoint(checkpoint=Checkpoint(
                session_id=self.session_id, turn=self.turn, messages=messages,
                usage=self.usage.model_copy(deep=True), context_limit=self.context_limit,
                context_left=self.context_left, status=status, metadata={**metadata, "run_id": self.run_id}))
            await self.h.inbox.acknowledge(self.session_id, messages, self.refused)

    async def inject(self, items: List[InboxItem]) -> None:
        for item in items:
            self.messages.append(inbox_message(item))
            user = item.origin == "user"
            if user:
                await self.check_input(item.content, item)
            await self.h.emit("message_injected", {
                "turn": self.turn, "role": "user", "content": item.content, "source": "user" if user else item.kind,
                "kind": "user_input" if user else item.kind, "origin": item.origin, "inbox_id": item.id,
                "source_id": item.source_id, "wake": item.wake, "payload": dict(item.payload), "injected_at": time.time()})
        if items:
            await self.persist("running")

    def check_limit(self, name: str, value: float, limits: Optional[RunLimits] = None) -> None:
        limits = limits or self.h.limits
        maximum_by_name: dict[str, float | int | None] = {
            "max_turns": limits.max_turns,
            "max_tool_calls": limits.max_tool_calls,
            "max_runtime_seconds": limits.max_runtime_seconds,
            "max_tokens": limits.max_tokens,
            "max_cost_usd": limits.max_cost_usd,
        }
        maximum = maximum_by_name[name]
        if maximum is not None and (value > maximum or (name == "max_runtime_seconds" and value >= maximum)):
            raise HarnessLimitExceeded(name, value, float(maximum), f"Harness exceeded {name}={maximum}")

    def remaining(self) -> Optional[float]:
        return None if self.deadline is None else self.deadline - time.monotonic()

    def runtime_exceeded(self) -> HarnessLimitExceeded:
        maximum = self.h.limits.max_runtime_seconds or 0.0
        elapsed = maximum - max(self.remaining() or 0.0, 0.0)
        return HarnessLimitExceeded("max_runtime_seconds", float(elapsed), float(maximum),
                                    f"Harness exceeded max_runtime_seconds={maximum}")

    async def model_turn(self, context: Mapping[str, str]):
        h = self.h
        estimate = await self.compact_if_needed()
        updated = with_turn_context(self.messages, context)
        if updated is not self.messages:
            self.messages[:] = updated
            estimate = estimate_prompt_tokens(self.messages)
        turn_started = time.monotonic()
        await h.emit("turn_started", with_started({"turn": self.turn, "message_count": len(self.messages)}))
        request = list(self.messages)
        await h.notify_addons("before_model", turn=self.turn, messages=request)
        streamed, request = await self.stream(request, estimate, turn_started)
        self.charge(streamed.attempt_usage)
        self.stop_reason = streamed.interruption or "completed"
        sizes = message_size_breakdown(request)
        estimate = sum(item["tokens"] for item in sizes)
        budget = streamed.budget_tokens
        self.context_left = max(self.context_limit - budget, 0) if self.context_limit is not None else None
        await h.emit("context", {"turn": self.turn, "context_limit": self.context_limit, "tokens_used": budget,
                                 "estimated_message_tokens": estimate, "context_left": self.context_left,
                                 "utilization": budget / self.context_limit if self.context_limit else None,
                                 "message_sizes": sizes})
        if h.state.should_warn(self.context_left):
            await h.emit("context_warning", {"turn": self.turn, "context_limit": self.context_limit,
                                             "tokens_used": budget, "context_left": self.context_left,
                                             "threshold": h.state.context_warn_threshold})
        calls = build_tool_calls(streamed.pending_calls)
        pauses = h.spawn_depth == 0 and h.approver is None
        if streamed.interruption:
            for call in calls:
                call.problem, call.result_status = _cut_off_call(streamed.interruption), "error"
        gated = [call for call in calls if pauses and not call.problem and self.needs_approval(call)]
        for call in gated:
            call.metadata[APPROVAL_OF] = fingerprint(h.tools[call.name])
        h.state.add_assistant_message(self.messages, streamed.assistant_text, calls or None,
                                      provider_state=streamed.provider_state)
        if calls:
            self.pending = gated
        if calls and not self.pending:
            await self.persist("running")
            await run_tools(self, calls)
        return streamed.assistant_text, calls, budget, sizes

    async def compact_if_needed(self) -> int:
        estimate = estimate_prompt_tokens(self.messages)
        limit, left = self.context_limit, self.context_left
        used = max(estimate, limit - left if limit is not None and left is not None else 0)
        left_now = max(limit - used, 0) if limit is not None else None
        compacted = await self.h.state.maybe_compact(self.messages, turn=self.turn, context_limit=limit,
                                                     tokens_used=used, context_left=left_now, emit=self.h.emit)
        if compacted is self.messages:
            return estimate
        await self.h.notify_addons("on_compact", turn=self.turn, messages=compacted, context_limit=limit,
                                   tokens_used=used, context_left=left_now)
        self.messages[:] = compacted
        return estimate_prompt_tokens(self.messages)

    async def ask(self, messages: List[Message], instruction: str) -> str:
        h = self.h
        request = list(messages)
        await h.notify_addons("before_model", turn=self.turn, messages=request)
        request = [*project_images(request), Message(role="user", content=instruction)]
        streamed = StreamedTurn()

        async def emit(name: str, payload: Dict[str, Any]) -> None:
            if name in {"usage", "model_retry_scheduled"}:
                await h.emit(name, {**payload, "purpose": "summary"})

        try:
            async for event in self.provider_events(request, free_choice=True):
                await streamed.fold(event, turn=self.turn, usage=self.usage, emit=emit,
                                    model_id=str(self.model_id or ""))
            if not streamed.saw_usage:
                await self.estimate_usage(request, streamed)
        finally:
            self.charge(streamed.attempt_usage)
        if streamed.incomplete_reason or not streamed.saw_done:
            raise RuntimeError(f"the reply was cut off: {streamed.incomplete_reason or 'stream_ended'}")
        return "" if streamed.pending_calls else streamed.assistant_text.strip()

    async def stream(self, request: List[Message], estimate: int, turn_started: float) -> tuple[StreamedTurn, List[Message]]:
        streamed = StreamedTurn(budget_tokens=estimate, estimated_message_tokens=estimate)
        first_output_ms: Optional[int] = None
        projected = request
        for attempt in range(4):
            projected, retry_request, first_output_ms = await self._stream_attempt(
                request, attempt, streamed, turn_started, first_output_ms)
            if retry_request is None:
                break
            request = retry_request
        await self._finalize_stream(projected, streamed, turn_started, first_output_ms)
        return streamed, projected

    async def _stream_attempt(self, request: List[Message], attempt: int, streamed: StreamedTurn,
                              turn_started: float, first_output_ms: Optional[int]) -> tuple[List[Message], Optional[List[Message]], Optional[int]]:
        h = self.h
        projected = project_images(request)
        if projected is not request:
            await h.emit("context_image_projection", {"turn": self.turn, "message":
                "Older images were omitted from the model request to limit its size. Original images are retained."})
        saw_event = False
        try:
            async for event in self.provider_events(projected):
                saw_event = saw_event or event.type != "retry"
                if first_output_ms is None and (event.type == "toolcall_start" or (
                        event.type in {"text_delta", "reasoning_delta"} and event.delta)):
                    first_output_ms = round((time.monotonic() - turn_started) * 1000)
                await streamed.fold(event, turn=self.turn, usage=self.usage, emit=h.emit,
                                    model_id=str(self.model_id or ""))
            if not streamed.saw_done or streamed.incomplete_reason:
                streamed.interruption = streamed.incomplete_reason or streamed.interruption or "stream_ended"
            return projected, None, first_output_ms
        except asyncio.CancelledError:
            raise
        except RequestTooLargeError as exc:
            reduced = None
            if not saw_event and attempt < 3:
                compacted = await self.compact_refused(projected) if exc.context_exceeded and attempt == 0 else None
                reduced = compacted or reduce_request(projected)
            if reduced is None:
                raise
            streamed.interruption = None
            await h.emit("model_retry_scheduled", {"turn": self.turn, "retry_after": 0.0,
                "attempt": attempt + 1, "reason": "request_too_large", "resets_stream": False,
                "message": "Request too large; retrying with a smaller projection. Original conversation is retained."})
            return projected, reduced, first_output_ms
        except Exception as exc:
            if isinstance(exc, (HarnessCancelled, HarnessLimitExceeded)):
                raise
            if not streamed.started:
                if not await self.fall_back(exc):
                    raise
                streamed.reset(self.usage)
                return projected, request, first_output_ms
            streamed.interruption = _interruption_reason(exc)
            return projected, None, first_output_ms

    async def compact_refused(self, refused: List[Message]) -> Optional[List[Message]]:
        """Compact after the model refused a request as too long. ``None`` when that frees too little."""
        h, state = self.h, self.h.state
        size = estimate_prompt_tokens(refused)
        self.context_limit = state.lower_context_limit(str(self.model_id), size)
        self.context_left = None
        if state.compactor is None or state.context_compact_ratio is None:
            return None
        compacted = await state.compact(self.messages, turn=self.turn, context_limit=self.context_limit,
                                        tokens_used=size, context_left=0, emit=h.emit)
        if estimate_prompt_tokens(compacted) >= self.context_limit * state.context_compact_ratio:
            return None
        await h.notify_addons("on_compact", turn=self.turn, messages=compacted, context_limit=self.context_limit,
                              tokens_used=size, context_left=0)
        self.messages[:] = compacted
        request = list(compacted)
        await h.notify_addons("before_model", turn=self.turn, messages=request)
        return request

    def has_fallback(self) -> bool:
        fallback = self.h.config.fallback_model_id
        return bool(fallback) and fallback != self.model_id

    async def fall_back(self, exc: Exception) -> bool:
        """Switch this run to the fallback model when the primary one is unavailable."""
        fallback = self.h.config.fallback_model_id
        if not self.has_fallback() or not is_retryable(exc):
            return False
        self.model_id = fallback
        self.context_limit = self.h.state.context_limit(fallback)
        await self.h.emit("model_retry_scheduled", {
            "turn": self.turn, "retry_after": 0.0, "attempt": 1, "reason": "fallback_model", "resets_stream": False,
            "message": f"The model is unavailable; continuing this run with {fallback}."})
        return True

    async def _finalize_stream(self, projected: List[Message], streamed: StreamedTurn,
                               turn_started: float, first_output_ms: Optional[int]) -> None:
        if streamed.interruption and (streamed.started or streamed.incomplete_reason):
            await self.h.emit("response_interrupted", {
                "turn": self.turn, "reason": streamed.interruption,
                "message": _interruption_message(streamed.interruption),
            })
        estimate = estimate_prompt_tokens(projected)
        streamed.estimated_message_tokens = estimate
        if not streamed.saw_usage:
            streamed.budget_tokens = estimate
            await self.estimate_usage(projected, streamed)
        await self.h.emit("turn_completed", with_ended({"turn": self.turn, "had_tool_calls": bool(streamed.pending_calls),
                                                        "first_output_ms": first_output_ms}, turn_started))

    async def provider_events(self, request: List[Message], *, free_choice: bool = False) -> AsyncIterator[StreamEvent]:
        h = self.h
        options: Dict[str, Any] = {}
        if h.reasoning_effort is not None:
            options["reasoning_effort"] = h.reasoning_effort
        if h.model_settings is not None:
            options["settings"] = (
                _unforced(h.model_settings) if self.tool_calls or free_choice else h.model_settings)
        if headers := session_headers(str(self.model_id), self.session_id):
            options["extra_headers"] = headers
        events = self.through_outages(lambda: h.registry.stream(self.model_id, request, self.tool_schemas, **options))
        try:
            remaining = self.remaining()
            if remaining is None:
                async for event in events:
                    yield event
                return
            if remaining <= 0:
                raise self.runtime_exceeded()
            try:
                async with asyncio.timeout(remaining):
                    async for event in events:
                        yield event
            except TimeoutError:
                raise self.runtime_exceeded() from None
        finally:
            try:
                await events.aclose()
            except RuntimeError:
                pass

    async def through_outages(self, open_stream: Callable[[], AsyncIterator[StreamEvent]]) -> AsyncIterator[StreamEvent]:
        """Keep asking while the provider can't be reached, for up to ``max_outage_seconds``."""
        patience = 0.0 if self.has_fallback() else self.h.config.max_outage_seconds or 0.0
        failed_at: Optional[float] = None
        for attempt in count(1):
            answered = False
            events = open_stream()
            try:
                async for event in events:
                    if event.type == "retry":
                        answered = answered and not event.retry_resets_stream
                    else:
                        answered = True
                    yield event
                return
            except Exception as exc:
                failed_at = failed_at or time.monotonic()
                left = patience - (time.monotonic() - failed_at)
                if answered or left <= 0 or not is_retryable(exc):
                    raise
                delay = min(OUTAGE_FIRST_DELAY * 2 ** min(attempt - 1, 10), OUTAGE_MAX_DELAY, left)
                reason = retry_reason_for(exc)
            finally:
                try:
                    await events.aclose()
                except RuntimeError:
                    pass
            yield StreamEvent(type="retry", retry_after=delay, retry_attempt=attempt, retry_reason=reason)
            await asyncio.sleep(delay)

    async def estimate_usage(self, request: List[Message], streamed: StreamedTurn) -> None:
        prompt = estimate_prompt_tokens(request)
        arguments = "".join(pending.arguments_json for pending in streamed.pending_calls.values())
        completion = estimate_completion_tokens(streamed.assistant_text, tool_arguments_json=arguments)
        cost = turn_cost(str(self.model_id or ""), input_tokens=prompt, output_tokens=completion)
        estimated = UsageTotals(prompt_tokens=prompt, completion_tokens=completion,
                                total_tokens=prompt + completion, cost_usd=cost)
        self.usage.add(estimated)
        streamed.attempt_usage.add(estimated)
        streamed.budget_tokens = prompt
        await self.h.emit("usage", {
            "turn": self.turn, "prompt_tokens": prompt, "completion_tokens": completion,
            "total_tokens": prompt + completion, "cumulative_tokens": self.usage.total_tokens, "estimated": True,
            "model_id": self.model_id, "cost_usd": cost, "session_cost": cost})

def _unforced(settings: ModelSettings) -> ModelSettings:
    """Drop a forced tool choice, which would otherwise make every turn call a tool."""
    if settings.tool_choice in (None, "auto", "none"):
        return settings
    return settings.model_copy(update={"tool_choice": None})


def _exception_chain(exc: BaseException) -> list[BaseException]:
    chain = [exc]
    seen = {id(exc)}
    current: Optional[BaseException] = exc
    while current is not None:
        nxt = current.__cause__ or current.__context__
        if nxt is None or id(nxt) in seen:
            break
        seen.add(id(nxt))
        chain.append(nxt)
        current = nxt
    return chain


def _interruption_reason(exc: BaseException) -> str:
    reason = ""
    for item in _exception_chain(exc):
        text = f"{type(item).__name__} {item}".lower()
        if "sleep" in text or "suspend" in text:
            return "sleep"
        if not reason and "timeout" in text:
            reason = "stalled"
        elif not reason and any(token in text for token in ("connect", "reset", "closed", "broken", "protocol", "network")):
            reason = "connection"
    return reason or "connection"


def _cut_off_call(reason: str) -> str:
    hint = " Use shorter arguments or split the work." if reason == "max_output_tokens" else ""
    return f"Not run: the reply was cut off ({reason}), so this call may be incomplete. Send it again if needed.{hint}"


def _interruption_message(reason: str) -> str:
    detail = {
        "sleep": "Your computer went to sleep mid-response.",
        "connection": "The connection dropped mid-response.",
        "stalled": "The response stopped arriving.",
        "stream_ended": "The response stream ended early.",
        "max_output_tokens": "The model reached its output token limit.",
        "context_window_exceeded": "The model ran out of context window.",
        "content_filter": "The provider's content filter stopped the response.",
        "refusal": "The model declined to answer.",
    }.get(reason, "The response stream ended early.")
    return f"{detail} The response above may be incomplete."
