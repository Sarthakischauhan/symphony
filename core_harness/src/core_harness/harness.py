"""``CoreHarness``: tools, add-ons, and the run loop.

A run alternates model turns and tool calls until the model answers without
calling a tool, or a limit stops it. Every step is reported as an event on the
sink; clients steer a run with ``submit``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from itertools import count
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Mapping, Optional, Sequence, Type, TypeVar

from core_ai.content import text_from_content
from core_ai.models.pricing import turn_cost
from core_ai.providers.http import RequestTooLargeError
from core_ai.registry import ModelRegistry
from core_ai.types import Content, Message, StreamEvent

from core_harness.addons import HOOKS, Addon, Checkpoint, NullPersistence
from core_harness.context import (HarnessState, bound_tool_result, estimate_completion_tokens,
                                  estimate_prompt_tokens, message_size_breakdown, normalize_tool_protocol,
                                  with_turn_context)
from core_harness.events import TERMINAL_RUN_EVENTS, EventSink, with_ended, with_started
from core_harness.inbox import InboxItem, SessionInbox, inbox_message
from core_harness.request_projection import project_images, reduce_request
from core_harness.types import (EVENT_SCHEMA_VERSION, Answer, HarnessCancelled, HarnessLimitExceeded,
                                HarnessResult, Interrupt, Op, PendingToolCall, RunLimits, SettingsSource, Tool,
                                ToolCall, ToolResult, UsageTotals, UserInput, current_tool_call_id, event_name,
                                resolve_harness_config)

logger = logging.getLogger(__name__)
AddonT = TypeVar("AddonT", bound=Addon)


class CoreHarness:
    """Model, tools, add-ons, limits, and ``run``."""

    def __init__(self, *, registry: ModelRegistry, model_id: str, system_prompt: str, config: SettingsSource,
                 reasoning_effort: Optional[str] = None, tools: Optional[List[Tool]] = None,
                 sink: Optional[EventSink] = None, session_id: Optional[str] = None,
                 addons: Optional[Sequence[Addon]] = None, agent_id: Optional[str] = None,
                 parent_id: Optional[str] = None, spawn_depth: int = 0) -> None:
        self.config = config = resolve_harness_config(config)
        self.registry = registry
        self.model_id = model_id
        self.reasoning_effort = reasoning_effort
        self.system_prompt = system_prompt
        self.sink = sink or EventSink()
        self.persistence = NullPersistence()
        self.session_id = session_id
        self._anonymous_session_id = str(uuid.uuid4())
        self.limits = RunLimits(max_turns=config.max_turns, max_tool_calls=config.max_tool_calls,
                                max_runtime_seconds=config.max_runtime_seconds, max_tokens=config.max_tokens)
        self.max_turns = config.max_turns
        self.tool_result_max_chars = config.tool_result_max_chars
        self.context_target_tokens = config.context_target_tokens
        self.agent_id = agent_id or str(uuid.uuid4())
        self.parent_id = parent_id
        self.spawn_depth = spawn_depth
        self.max_spawn_depth = config.max_spawn_depth
        self.state = HarnessState(context_limits=config.context_limits,
                                  context_warn_threshold=config.context_warn_threshold,
                                  context_compact_ratio=config.context_compact_ratio,
                                  context_target_tokens=config.context_target_tokens)
        # Identity stamped on every event of the active run.
        self._active_run_id: Optional[str] = None
        self._active_session_id: Optional[str] = None
        self._active_run_started_ts: Optional[float] = None
        self._event_seq = 0
        self.child_tasks: Dict[str, Any] = {}
        self.inbox = SessionInbox(self)
        self._run_task: Optional[asyncio.Task[Any]] = None
        self._interrupt_reason: Optional[str] = None
        self._last_run_status = "idle"
        self.addons: List[Addon] = []
        self.tools: Dict[str, Tool] = {}
        for tool in tools or []:
            self.register_tool(tool)
        for addon in addons or []:
            self.register_addon(addon)

    # --- registration ---------------------------------------------------------

    def register_tool(self, tool: Tool) -> None:
        if tool.name in self.tools:
            raise ValueError(f"duplicate tool name: {tool.name!r}")
        self.tools[tool.name] = tool

    def tool_schemas(self) -> List[Dict[str, Any]]:
        return [tool.get_schema() for tool in self.tools.values()]

    def register_addon(self, addon: Addon) -> None:
        if any(existing.name == addon.name for existing in self.addons):
            raise ValueError(f"duplicate addon name: {addon.name!r}")
        addon.attach(self)
        self.addons.append(addon)

    def find_addon(self, kind: Type[AddonT]) -> Optional[AddonT]:
        return next((addon for addon in self.addons if isinstance(addon, kind)), None)

    async def notify_addons(self, hook: str, **payload: Any) -> Any:
        """Call ``hook`` on every add-on in order. ``before_tool`` stops at the first deny reason."""
        if hook not in HOOKS:
            raise ValueError(f"unknown addon hook: {hook!r}")
        for addon in self.addons:
            reason = await getattr(addon, hook)(**payload)
            if hook == "before_tool" and reason:
                return reason
        return None

    # --- events -----------------------------------------------------------------

    async def emit(self, event_type: Any, payload: Optional[Dict[str, Any]] = None) -> None:
        """Stamp run identity and order, journal the event, then hand it to the sink."""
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

    # --- inbound operations -------------------------------------------------------

    def submit(self, op: Op) -> bool:
        """Send an ``Interrupt``, ``Answer`` or ``UserInput`` into this harness. True when accepted.

        ``Interrupt`` and ``UserInput`` need an active run; ``Answer`` needs a
        waiting question. Call it on the run's event loop.
        """
        if isinstance(op, Answer):
            return self.sink.interaction.answer(op.request_id, op.value)
        task = self._run_task
        if task is None or task.done():
            return False
        if isinstance(op, Interrupt):
            if self._interrupt_reason is None:  # A second cancel would land inside the first's handler.
                self._interrupt_reason = op.reason
                task.cancel()
            return True
        if isinstance(op, UserInput):
            self.inbox.steer(op.content, self.current_session_id)
            return True
        raise TypeError(f"unknown op: {type(op).__name__}")

    @property
    def running(self) -> bool:
        return self._run_task is not None and not self._run_task.done()

    @property
    def current_session_id(self) -> str:
        return (self._active_session_id if self.running else None) or self.session_id or self._anonymous_session_id

    async def spawn(self, prompt: Content, *, label: str = "", child_config: Any = None) -> HarnessResult:
        """Run a child harness to completion. Needs a registered ``SubagentAddon``."""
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

    # --- running ------------------------------------------------------------------

    async def run(self, user_input: Optional[Content] = None, *, conversation: Optional[List[Message]] = None,
                  session_id: Optional[str] = None) -> HarnessResult:
        """Run turns until the model stops calling tools or a limit is hit."""
        if self.running:
            raise RuntimeError("this harness already has an active run")
        session = session_id or self.current_session_id
        self._run_task = asyncio.current_task()
        self._interrupt_reason = None
        status = "failed"
        try:
            result = await _Run(self, session).execute(user_input, conversation)
            status = "completed"
            return result
        except HarnessCancelled:
            status = "cancelled"
            raise
        except HarnessLimitExceeded:
            status = "limit_exceeded"
            raise
        finally:
            self._run_task = None
            await self.inbox.end_run(session, status)

    async def _initial_messages(self, session_id: str, user_input: Optional[Content],
                                conversation: Optional[List[Message]]) -> List[Message]:
        prior = conversation
        if prior is None:
            prior = await self.persistence.load_conversation(session_id=session_id)
        history = [message for message in normalize_tool_protocol(prior or []) if message.role != "system"]
        messages = [Message(role="system", content=self.system_prompt), *history]
        if user_input is not None:
            self.state.add_user_message(messages, user_input)
        return messages


# --- one run ---------------------------------------------------------------------


@dataclass
class StreamedTurn:
    """What one provider stream produced: text, reasoning, tool calls and usage."""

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


class _Run:
    """State of one ``CoreHarness.run``: messages, usage, turn counter, and limits."""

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

    # --- the loop ---------------------------------------------------------------

    async def execute(self, user_input: Optional[Content], conversation: Optional[List[Message]]) -> HarnessResult:
        h = self.h
        if user_input is None and not await h.inbox.has_waking(self.session_id):
            return HarnessResult(output_text="", messages=[])
        h.inbox.begin_run(automatic=user_input is None)
        h._active_run_id, h._active_session_id = self.run_id, self.session_id
        h._active_run_started_ts, h._event_seq = None, 0
        started_at = time.time()
        self.messages = await h._initial_messages(self.session_id, user_input, conversation)
        await h.emit("run_started", with_started({
            "model_id": h.model_id, "tool_names": list(h.tools),
            "prompt": "" if user_input is None else text_from_content(user_input),
            "origin": "automated" if user_input is None else "user"}, at=started_at))
        await h.notify_addons("before_run", messages=self.messages, emit=h.emit)
        # Read after before_run so add-ons can still register tools or change the model.
        self.context_limit = h.state.context_limit(h.model_id)
        self.tool_schemas = h.tool_schemas()
        await self.persist("running")
        try:
            for self.turn in count() if h.max_turns is None else range(h.max_turns):
                self.check_limit("max_runtime_seconds", time.monotonic() - self.started)
                self.check_limit("max_tokens", self.usage.total_tokens)
                await self.inject(await h.inbox.deliver(self.session_id))
                context: Dict[str, str] = {}
                await h.notify_addons("before_turn", turn=self.turn, messages=self.messages, context=context)
                text, calls, budget, sizes = await self.model_turn(context)
                await h.notify_addons("after_turn", turn=self.turn, messages=self.messages,
                                      had_tool_calls=bool(calls))
                self.tool_calls.extend(calls)
                self.check_limit("max_tool_calls", len(self.tool_calls))
                self.check_limit("max_tokens", self.usage.total_tokens)
                if not calls and not await h.inbox.has_waking(self.session_id):
                    return await self.complete(user_input, text, budget, sizes)
                await self.persist("running")
            raise HarnessLimitExceeded("max_turns", float(h.max_turns), float(h.max_turns),
                                       f"Harness exceeded max_turns={h.max_turns}")
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None:
                task.uncancel()
            reason = h._interrupt_reason or "cancelled"  # An Interrupt names its reason; a bare cancel does not.
            await self.stop("run_cancelled", "cancelled", "cancelled", {"reason": reason})
            raise HarnessCancelled(reason) from None
        except HarnessCancelled as exc:
            await self.stop("run_cancelled", "cancelled", "cancelled", {"reason": str(exc)})
            raise
        except HarnessLimitExceeded as exc:
            await self.stop("run_limit_exceeded", "limit_exceeded", "failed",
                            {"limit": exc.limit, "value": exc.value, "max": exc.maximum, "message": str(exc)},
                            persisted={"limit": exc.limit, "message": str(exc)})
            raise
        except Exception as exc:
            error = {"error_type": type(exc).__name__, "message": str(exc)}
            await self.stop("run_failed", "failed", "failed", error)
            raise

    async def complete(self, user_input: Optional[Content], text: str, budget: int, sizes: List[Dict[str, Any]]) -> HarnessResult:
        h = self.h
        await self.persist("completed", output_text=text)
        context = {"context_limit": self.context_limit, "tokens_used": budget, "context_left": self.context_left,
                   "utilization": budget / self.context_limit if self.context_limit else None, "message_sizes": sizes}
        await h.emit("run_completed", with_ended({"turn": self.turn, "output_text": text,
                                                  "usage": self.usage.model_dump(), "context": context}, self.started))
        await self.summary("completed")
        result = HarnessResult(output_text=text, messages=self.messages, tool_calls=self.tool_calls, usage=self.usage,
                               context_limit=self.context_limit, context_left=self.context_left)
        task = "" if user_input is None else text_from_content(user_input)
        try:
            await h.notify_addons("after_run", task=task, result=result, messages=self.messages, emit=h.emit)
        except Exception:
            logger.exception("after_run addon failed; completed run is unaffected")
        return result

    async def stop(self, event: str, summary: str, status: str, details: Dict[str, Any],
                   persisted: Optional[Dict[str, Any]] = None) -> None:
        """Report a run that did not complete: event, summary, then the checkpoint."""
        await self.h.shutdown_children()
        await self.h.emit(event, with_ended({"turn": self.turn, **details}, self.started))
        await self.summary(summary)
        await self.persist(status, **(details if persisted is None else persisted))

    async def summary(self, status: str) -> None:
        await self.h.emit("run_summary", with_ended({"label": "summary so far", "summary": "", "status": status,
                                                     "turn": self.turn}, self.started))

    async def persist(self, status: str, **metadata: Any) -> None:
        store = self.h.persistence
        await store.save_conversation(session_id=self.session_id, messages=list(self.messages))
        await store.save_checkpoint(checkpoint=Checkpoint(
            session_id=self.session_id, turn=self.turn, messages=list(self.messages),
            usage=self.usage.model_copy(deep=True), context_limit=self.context_limit,
            context_left=self.context_left, status=status, metadata={**metadata, "run_id": self.run_id}))
        await self.h.inbox.acknowledge(self.session_id)

    async def inject(self, items: List[InboxItem]) -> None:
        for item in items:
            self.messages.append(inbox_message(item))
            user = item.origin == "user"
            await self.h.emit("message_injected", {
                "turn": self.turn, "role": "user", "content": item.content, "source": "user" if user else item.kind,
                "kind": "user_input" if user else item.kind, "origin": item.origin, "inbox_id": item.id,
                "source_id": item.source_id, "wake": item.wake, "injected_at": time.time()})

    # --- limits -------------------------------------------------------------------

    def check_limit(self, name: str, value: float) -> None:
        maximum = getattr(self.h.limits, name)
        if maximum is not None and (value > maximum or (name == "max_runtime_seconds" and value >= maximum)):
            raise HarnessLimitExceeded(name, value, float(maximum), f"Harness exceeded {name}={maximum}")

    def remaining(self) -> Optional[float]:
        return None if self.deadline is None else self.deadline - time.monotonic()

    def runtime_exceeded(self) -> HarnessLimitExceeded:
        maximum = self.h.limits.max_runtime_seconds or 0.0
        elapsed = maximum - max(self.remaining() or 0.0, 0.0)
        return HarnessLimitExceeded("max_runtime_seconds", float(elapsed), float(maximum),
                                    f"Harness exceeded max_runtime_seconds={maximum}")

    # --- one model turn --------------------------------------------------------------

    async def model_turn(self, context: Mapping[str, str]):
        """Compact if needed, stream the model, record its message, and run its tool calls."""
        h = self.h
        estimate = await self.compact_if_needed()
        request = with_turn_context(self.messages, context)
        if request is not self.messages:
            estimate = estimate_prompt_tokens(request)
        turn_started = time.monotonic()
        await h.emit("turn_started", with_started({"turn": self.turn, "message_count": len(self.messages)}))
        streamed, request = await self.stream(request, estimate, turn_started)
        estimate = estimate_prompt_tokens(request)

        sizes = message_size_breakdown(request)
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
        h.state.add_assistant_message(self.messages, streamed.assistant_text, calls or None,
                                      provider_state=streamed.provider_state)
        if calls:
            await self.run_tools(calls)
        return streamed.assistant_text, calls, budget, sizes

    async def compact_if_needed(self) -> int:
        """Compact when the larger of the estimate and the last real prompt crosses the threshold."""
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

    async def stream(self, request: List[Message], estimate: int, turn_started: float) -> tuple[StreamedTurn, List[Message]]:
        h = self.h
        streamed = StreamedTurn(budget_tokens=estimate, estimated_message_tokens=estimate)
        first_output_ms = None
        for attempt in range(4):
            projected = project_images(request)
            if projected is not request:
                await h.emit("context_image_projection", {"turn": self.turn, "message":
                    "Older images were omitted from the model request to limit its size. Original images are retained."})
            saw_event = False
            try:
                async for event in self.provider_events(projected):
                    saw_event = True
                    if first_output_ms is None and (event.type == "toolcall_start" or (
                            event.type in {"text_delta", "reasoning_delta"} and event.delta)):
                        first_output_ms = round((time.monotonic() - turn_started) * 1000)
                    await dispatch_stream_event(event, turn=self.turn, usage=self.usage, streamed=streamed,
                                                emit=h.emit, model_id=str(h.model_id or ""))
                if streamed.saw_done:
                    if streamed.incomplete_reason:
                        streamed.interruption = streamed.interruption or "stream_ended"
                    break
                streamed.interruption = streamed.interruption or "stream_ended"
                break
            except asyncio.CancelledError:
                raise
            except RequestTooLargeError:
                reduced = reduce_request(projected) if not saw_event and attempt < 3 else None
                if reduced is None:
                    raise
                request = reduced
                streamed.interruption = None
                await h.emit("model_retry_scheduled", {"turn": self.turn, "retry_after": 0.0,
                    "attempt": attempt + 1, "reason": "request_too_large", "resets_stream": False,
                    "message": "Request too large; retrying with a smaller projection. Original conversation is retained."})
            except Exception as exc:
                if isinstance(exc, (HarnessCancelled, HarnessLimitExceeded)) or not _started_response(streamed):
                    raise
                streamed.interruption = _interruption_reason(exc)
                break
        if streamed.interruption and _started_response(streamed):
            await h.emit("response_interrupted", {
                "turn": self.turn, "reason": streamed.interruption,
                "message": _interruption_message(streamed.interruption),
            })
        estimate = estimate_prompt_tokens(projected)
        streamed.estimated_message_tokens = estimate
        if not streamed.saw_usage:
            streamed.budget_tokens = estimate
            await self.estimate_usage(projected, streamed)
        await h.emit("turn_completed", with_ended({"turn": self.turn, "had_tool_calls": bool(streamed.pending_calls),
                                                   "first_output_ms": first_output_ms}, turn_started))
        return streamed, projected

    async def provider_events(self, request: List[Message]) -> AsyncIterator[StreamEvent]:
        h = self.h
        options: Dict[str, Any] = {}
        if h.reasoning_effort is not None:
            options["reasoning_effort"] = h.reasoning_effort
        if self.session_id and str(h.model_id).startswith("grok:"):
            options["extra_headers"] = {"x-grok-conv-id": self.session_id}
        events = h.registry.stream(h.model_id, request, self.tool_schemas, **options)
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

    async def estimate_usage(self, request: List[Message], streamed: StreamedTurn) -> None:
        """Report estimated usage when the provider sent none."""
        prompt = estimate_prompt_tokens(request)
        arguments = "".join(pending.arguments_json for pending in streamed.pending_calls.values())
        completion = estimate_completion_tokens(streamed.assistant_text, tool_arguments_json=arguments)
        self.usage.add(UsageTotals(prompt_tokens=prompt, completion_tokens=completion,
                                   total_tokens=prompt + completion))
        streamed.budget_tokens = prompt
        await self.h.emit("usage", {
            "turn": self.turn, "prompt_tokens": prompt, "completion_tokens": completion,
            "total_tokens": prompt + completion, "cumulative_tokens": self.usage.total_tokens, "estimated": True,
            "model_id": self.h.model_id,
            "session_cost": turn_cost(str(self.h.model_id or ""), input_tokens=prompt, output_tokens=completion)})

    # --- tools ------------------------------------------------------------------------

    async def run_tools(self, calls: List[ToolCall]) -> None:
        """Run calls in order; consecutive parallel-safe tools run together, a few at a time.

        Results are committed in call order. A limit error stops later calls
        (each still gets an error result) and is raised after the batch.
        """
        h = self.h
        limit_error: Optional[HarnessLimitExceeded] = None
        slots = asyncio.Semaphore(h.config.max_parallel_tool_calls)

        async def run_one(call: ToolCall) -> ToolResult:
            nonlocal limit_error
            maximum = h.limits.max_tool_calls
            if limit_error is None and maximum is not None and self.tools_started >= maximum:
                limit_error = HarnessLimitExceeded("max_tool_calls", float(self.tools_started + 1), float(maximum),
                                                   f"Harness exceeded max_tool_calls={maximum}")
            if limit_error is not None:
                result = ToolResult(status="error", content=f"max_tool_calls={maximum} exceeded",
                                    error_type="HarnessLimitExceeded")
                await self.report_tool(call, result)
            else:
                self.tools_started += 1
                result = await self.execute_tool(call)
                if result.status == "timeout" and self.deadline is not None and time.monotonic() >= self.deadline:
                    limit_error = self.runtime_exceeded()
            call.result_status = result.status
            return result

        async def run_in_slot(call: ToolCall) -> ToolResult:
            async with slots:
                return await run_one(call)

        for batch in _batches(calls, lambda call: getattr(h.tools.get(call.name), "parallel", False)):
            if len(batch) == 1:
                results = [await run_one(batch[0])]
            else:
                tasks = [asyncio.create_task(run_in_slot(call)) for call in batch]
                try:
                    results = await asyncio.gather(*tasks)
                except BaseException:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    raise
            for call, result in zip(batch, results):
                h.state.add_tool_message(self.messages, call, self.bounded(result.for_model()))
                await h.notify_addons("on_tool", tool_call=call, result=result)
        if limit_error is not None:
            raise limit_error

    async def execute_tool(self, call: ToolCall) -> ToolResult:
        """Validate, ask add-ons, then invoke one tool between started/completed events."""
        h = self.h
        tool = h.tools.get(call.name)
        problem = call.arguments.pop("_decode_error", None)
        error_type = "ValueError"
        if not problem and tool is None:
            problem, error_type = f"Tool '{call.name}' is not registered.", "KeyError"
        if not problem:
            problem = _require_activity(call, tool)
        if not problem:
            problem = await h.notify_addons("before_tool", tool_name=call.name, arguments=dict(call.arguments),
                                            tool_call=call, emit=h.emit, sink=h.sink)
            error_type = "PermissionError"
        if problem:
            result = ToolResult(status="error", content=str(problem), error_type=error_type)
            await self.report_tool(call, result)
            return result
        started = await self.tool_started(call)
        result = await self.invoke(tool, call)
        await self.tool_completed(call, result, started)
        return result

    async def invoke(self, tool: Tool, call: ToolCall) -> ToolResult:
        token = current_tool_call_id.set(call.id)
        try:
            pending = tool.execute(sink=self.h.sink, args=call.arguments)
            remaining = self.remaining()
            raw = await (pending if remaining is None else asyncio.wait_for(pending, max(remaining, 0.0)))
            return ToolResult(status="success", content=_as_content(raw))
        except asyncio.TimeoutError:
            return ToolResult(status="timeout", content="tool execution exceeded remaining run time",
                              error_type="TimeoutError")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return ToolResult(status="error", content=str(exc) or type(exc).__name__, error_type=type(exc).__name__)
        finally:
            current_tool_call_id.reset(token)

    async def report_tool(self, call: ToolCall, result: ToolResult) -> None:
        """Started and completed events for a call that never ran."""
        await self.tool_completed(call, result, await self.tool_started(call))

    async def tool_started(self, call: ToolCall) -> float:
        await self.h.emit("tool_execution_started", with_started(
            {"tool_call_id": call.id, "tool_name": call.name, "arguments": call.arguments}))
        return time.monotonic()

    async def tool_completed(self, call: ToolCall, result: ToolResult, started: float) -> None:
        original = result.for_model()
        original_text = original if isinstance(original, str) else text_from_content(original)
        bounded = self.bounded(original)
        preview = bounded if isinstance(bounded, str) else text_from_content(bounded)
        await self.h.emit("tool_execution_completed", with_ended({
            "tool_call_id": call.id, "tool_name": call.name, "status": result.status, "result": preview,
            "truncated": preview != original_text, "original_chars": len(original_text)}, started))

    def bounded(self, value: Content) -> Content:
        """Cap tool output (each text part of a multi-part result) at ``tool_result_max_chars``."""
        limit = self.h.tool_result_max_chars
        if isinstance(value, list):
            return [{**part, "text": bound_tool_result(str(part.get("text") or ""), max_chars=limit)}
                    if isinstance(part, dict) and part.get("type") == "text" else part for part in value]
        return bound_tool_result(value, max_chars=limit)


# --- stream and tool helpers ------------------------------------------------------------


async def dispatch_stream_event(event: StreamEvent, *, turn: int, usage: UsageTotals, streamed: StreamedTurn,
                                emit: Callable[..., Awaitable[None]], model_id: str = "") -> None:
    """Fold one provider event into ``streamed``/``usage`` and emit the matching harness event."""
    kind = event.type
    if kind == "text_delta" and event.delta:
        streamed.reasoning_texts.clear()
        streamed.assistant_text += event.delta
        await emit("text_delta", {"turn": turn, "delta": event.delta})
    elif kind == "reasoning_delta" and event.delta:
        index = event.content_index
        text = streamed.reasoning_texts[index] = streamed.reasoning_texts.get(index, "") + event.delta
        await emit("reasoning_delta", {"turn": turn, "summary_index": index, "delta": event.delta, "text": text})
    elif kind == "toolcall_start":
        streamed.reasoning_texts.clear()
        # Some streams split id/name over several deltas: update the call, never replace it.
        pending = _pending_call(streamed, event, turn)
        if event.tool_call_id:
            pending.id = event.tool_call_id
        pending.name = event.tool_name or pending.name
        pending.metadata.update(event.tool_call_metadata or {})
        await emit("tool_call_started", {"turn": turn, "tool_call_id": pending.id, "tool_name": pending.name})
    elif kind == "toolcall_delta" and event.delta:
        pending = _pending_call(streamed, event, turn)
        pending.arguments_json += event.delta
        await emit("tool_call_delta", {"turn": turn, "tool_call_id": pending.id, "delta": event.delta})
    elif kind == "toolcall_arguments" and event.delta is not None:
        pending = _pending_call(streamed, event, turn)
        pending.arguments_json = event.delta
        await emit("tool_call_arguments", {"turn": turn, "tool_call_id": pending.id, "arguments": event.delta})
    elif kind == "provider_state":
        streamed.provider_state = event.provider_state
    elif kind == "retry":
        if event.retry_resets_stream:
            usage.add(streamed.attempt_usage, -1)
            streamed.assistant_text, streamed.saw_usage, streamed.saw_done = "", False, False
            streamed.incomplete_reason = streamed.interruption = None
            streamed.reasoning_texts.clear()
            streamed.pending_calls.clear()
            streamed.provider_state = None
            streamed.attempt_usage = UsageTotals()
            streamed.budget_tokens = streamed.estimated_message_tokens
        await emit("model_retry_scheduled", {"turn": turn, "retry_after": event.retry_after or 0.0,
                                             "attempt": event.retry_attempt or 1,
                                             "reason": event.retry_reason or "rate_limit",
                                             "resets_stream": event.retry_resets_stream})
    elif kind == "incomplete":
        streamed.incomplete_reason = event.incomplete_reason or "incomplete"
    elif kind == "done":
        streamed.saw_done = True
        streamed.interruption = None
    elif kind == "usage":
        attempt = UsageTotals(prompt_tokens=event.prompt_tokens or 0, completion_tokens=event.completion_tokens or 0,
                              reasoning_tokens=event.reasoning_tokens or 0, total_tokens=event.total_tokens or 0)
        usage.add(attempt)
        streamed.attempt_usage.add(attempt)
        streamed.saw_usage = True
        streamed.budget_tokens = event.prompt_tokens or usage.total_tokens
        cache = {"cache_read_tokens": event.cache_read_tokens, "cache_write_tokens": event.cache_write_tokens}
        cost = turn_cost(model_id, input_tokens=attempt.prompt_tokens, output_tokens=attempt.completion_tokens,
                         reasoning_tokens=attempt.reasoning_tokens,
                         **{key: value or 0 for key, value in cache.items()})
        await emit("usage", {"turn": turn, **attempt.model_dump(), "cumulative_tokens": usage.total_tokens,
                             "estimated": False, **cache, "model_id": model_id, "session_cost": cost})


def _started_response(streamed: StreamedTurn) -> bool:
    return bool(streamed.assistant_text or streamed.reasoning_texts or streamed.pending_calls)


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


def _interruption_message(reason: str) -> str:
    detail = {
        "sleep": "Your computer went to sleep mid-response.",
        "connection": "The connection dropped mid-response.",
        "stalled": "The response stopped arriving.",
        "stream_ended": "The response stream ended early.",
    }.get(reason, "The response stream ended early.")
    return f"{detail} The response above may be incomplete."


def _pending_call(streamed: StreamedTurn, event: StreamEvent, turn: int) -> PendingToolCall:
    """The call at this stream index, created on first sight; a real id replaces a placeholder."""
    pending = streamed.pending_calls.get(event.content_index)
    if pending is None:
        pending = streamed.pending_calls[event.content_index] = PendingToolCall(
            id=event.tool_call_id or f"toolcall-{turn}-{event.content_index}",
            metadata=dict(event.tool_call_metadata or {}) if event.type == "toolcall_start" else {})
    elif event.tool_call_id and pending.id.startswith("toolcall-"):
        pending.id = event.tool_call_id
    return pending


def build_tool_calls(pending_calls: Dict[int, PendingToolCall]) -> List[ToolCall]:
    """Decode argument JSON. A bad payload becomes ``_decode_error`` and an error result later."""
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


def _require_activity(call: ToolCall, tool: Any = None) -> Optional[str]:
    """A tool whose schema requires ``activity`` must get a non-empty ``verb`` and ``reason``."""
    parameters = getattr(tool, "parameters", None)
    if not isinstance(parameters, dict) or "activity" not in parameters.get("required", ()):
        return None
    activity = call.arguments.get("activity")
    if not isinstance(activity, dict):
        return f"{call.name} requires activity.verb and activity.reason"
    for key in ("verb", "reason"):
        value = activity.get(key)
        if not isinstance(value, str) or not value.strip():
            return f"{call.name} requires activity.{key}"
    return None


def _batches(calls: List[ToolCall], parallel: Callable[[ToolCall], bool]) -> List[List[ToolCall]]:
    """Group consecutive parallel-safe calls; every other call is its own batch."""
    batches: List[List[ToolCall]] = []
    for call in calls:
        if parallel(call) and batches and parallel(batches[-1][0]):
            batches[-1].append(call)
        else:
            batches.append([call])
    return batches


def _as_content(value: Any) -> Content:
    if isinstance(value, (str, list)):
        return value
    try:
        return json.dumps(value)
    except TypeError:
        return str(value)
