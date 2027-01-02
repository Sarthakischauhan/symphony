from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, List, Optional

from core_ai.content import text_from_content
from core_ai.types import Content

from core_harness.approval import denial
from core_harness.context import bound_tool_result, order_tool_results
from core_harness.events import with_ended, with_started
from core_harness.tools import Tool, current_tool_call_id
from core_harness.types import HarnessLimitExceeded, ToolCall, ToolResult

if TYPE_CHECKING:
    from core_harness.loop import _Run


NestedRunner = Callable[[list[ToolCall]], Awaitable[list[ToolResult]]]
current_nested_runner: ContextVar[NestedRunner] = ContextVar("nested_runner")


@dataclass
class _ToolBatchState:
    limit_error: Optional[HarnessLimitExceeded] = None


async def run_tools(run: _Run, calls: List[ToolCall]) -> None:
    state = _ToolBatchState()

    async def nested(children: list[ToolCall]) -> list[ToolResult]:
        return await _dispatch(run, children, state, record=False)

    token = current_nested_runner.set(nested)
    try:
        await _dispatch(run, calls, state, record=True)
    finally:
        current_nested_runner.reset(token)
    if state.limit_error is not None:
        raise state.limit_error


async def _dispatch(run: _Run, calls: list[ToolCall], state: _ToolBatchState, *, record: bool) -> list[ToolResult]:
    h = run.h
    outcomes = []
    slots = asyncio.Semaphore(h.config.max_parallel_tool_calls)
    for batch in _batches(calls, lambda call: bool((tool := h.tools.get(call.name)) is not None and tool.parallel)):
        if len(batch) == 1:
            results = [await _run_and_save(run, batch[0], state, record=record)]
        else:
            tasks = [asyncio.create_task(_run_tool_in_slot(run, call, slots, state, record=record)) for call in batch]
            try:
                results = await asyncio.gather(*tasks)
            except BaseException:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise
        for call, result in zip(batch, results):
            outcomes.append(result)
            await h.notify_addons("on_tool", tool_call=call, result=result)
    if record:
        order_tool_results(run.messages)
    return outcomes


async def _run_and_save(run: _Run, call: ToolCall, state: _ToolBatchState, *, record: bool) -> ToolResult:
    result = await _run_one_tool(run, call, state)
    if record:
        run.h.state.add_tool_message(run.messages, call, _bounded(run, result.for_model()))
        await run.persist("running")
    return result


async def _run_one_tool(run: _Run, call: ToolCall, state: _ToolBatchState) -> ToolResult:
    maximum = run.h.limits.max_tool_calls
    if state.limit_error is None and maximum is not None and run.tools_started >= maximum:
        state.limit_error = HarnessLimitExceeded("max_tool_calls", float(run.tools_started + 1), float(maximum),
                                                 f"Harness exceeded max_tool_calls={maximum}")
    if state.limit_error is not None:
        result = ToolResult(status="error", content=f"max_tool_calls={maximum} exceeded",
                            error_type="HarnessLimitExceeded")
        await _report_tool(run, call, result)
    else:
        run.tools_started += 1
        result = await _execute_tool(run, call)
        if result.status == "timeout" and run.deadline is not None and time.monotonic() >= run.deadline:
            state.limit_error = run.runtime_exceeded()
    call.result_status = result.status
    return result


async def _run_tool_in_slot(run: _Run, call: ToolCall, slots: asyncio.Semaphore,
                            state: _ToolBatchState, *, record: bool) -> ToolResult:
    async with slots:
        return await _run_and_save(run, call, state, record=record)


async def _execute_tool(run: _Run, call: ToolCall) -> ToolResult:
    h = run.h
    tool = h.tools.get(call.name)
    decode_error = call.arguments.pop("_decode_error", None)
    problem = call.problem or decode_error
    error_type = "ValueError"
    if not problem and tool is None:
        problem, error_type = f"Tool '{call.name}' is not registered.", "KeyError"
    if not problem and call.name in run.disabled_tools:
        problem, error_type = f"Tool '{call.name}' is not available.", "KeyError"
    if not problem:
        problem = _require_activity(call, tool)
    if not problem:
        problem = await h.notify_addons("before_tool", tool_name=call.name, arguments=call.arguments,
                                        tool_call=call, emit=h.emit, sink=h.sink)
        error_type = "PermissionError"
    if not problem and tool.needs_approval(call.arguments):
        decision = run.decisions.get(call.id)
        if decision is None and h.approver is not None:
            decision = await h.approver(call)
        problem, error_type = denial(decision), "PermissionError"
    if problem:
        result = ToolResult(status="error", content=str(problem), error_type=error_type)
        await _report_tool(run, call, result)
        return result
    run.started_calls[call.id] = call
    started = await _tool_started(run, call)
    result = await _invoke_tool(run, tool, call)
    result = await h.notify_addons("after_tool", tool_name=call.name, tool_call=call, result=result) or result
    await _tool_completed(run, call, result, started)
    return result


async def _invoke_tool(run: _Run, tool: Tool, call: ToolCall) -> ToolResult:
    token = current_tool_call_id.set(call.id)
    remaining = run.remaining()
    limits = [limit for limit in (tool.timeout, None if remaining is None else max(remaining, 0.0))
              if limit is not None]
    try:
        async with asyncio.timeout(min(limits, default=None)) as deadline:
            raw = await tool.execute(sink=run.h.sink, args=call.arguments)
        meta = tool.call_metadata(call.id)
        if isinstance(raw, ToolResult):
            if meta and not raw.metadata:
                return raw.model_copy(update={"metadata": dict(meta)})
            return raw
        return ToolResult(status="success", content=_as_content(raw), metadata=dict(meta))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        meta = tool.call_metadata(call.id)
        if isinstance(exc, TimeoutError) and (deadline.expired() or tool.on_error is None):
            own = tool.timeout is not None and min(limits) == tool.timeout
            return ToolResult(status="timeout", error_type="TimeoutError", content=(
                f"tool exceeded its {tool.timeout:g}s timeout" if own
                else "tool execution exceeded remaining run time"), metadata=dict(meta))
        handled = tool.on_error(exc) if tool.on_error else str(exc) or type(exc).__name__
        if isinstance(handled, ToolResult):
            if meta and not handled.metadata:
                return handled.model_copy(update={"metadata": dict(meta)})
            return handled
        return ToolResult(status="error", content=handled, error_type=type(exc).__name__, metadata=dict(meta))
    finally:
        current_tool_call_id.reset(token)


async def report_interrupted(run: _Run, call: ToolCall) -> None:
    await _tool_completed(run, call, ToolResult(status="cancelled", content="Interrupted before it finished."), None)


async def _report_tool(run: _Run, call: ToolCall, result: ToolResult) -> None:
    await _tool_completed(run, call, result, await _tool_started(run, call))


async def _tool_started(run: _Run, call: ToolCall) -> float:
    await run.h.emit("tool_execution_started", with_started(
        {"tool_call_id": call.id, "tool_name": call.name, "arguments": call.arguments}))
    return time.monotonic()


async def _tool_completed(run: _Run, call: ToolCall, result: ToolResult, started: Optional[float]) -> None:
    original = result.for_model()
    original_text = original if isinstance(original, str) else text_from_content(original)
    bounded = _bounded(run, original)
    preview = bounded if isinstance(bounded, str) else text_from_content(bounded)
    payload: dict[str, Any] = {
        "tool_call_id": call.id, "tool_name": call.name, "status": result.status, "result": preview,
        "truncated": preview != original_text, "original_chars": len(original_text),
    }
    if result.metadata:
        payload["metadata"] = dict(result.metadata)
    await run.h.emit("tool_execution_completed", payload if started is None else with_ended(payload, started))


def _bounded(run: _Run, value: Content) -> Content:
    limit = run.h.tool_result_max_chars
    if isinstance(value, list):
        return [{**part, "text": bound_tool_result(str(part.get("text") or ""), max_chars=limit)}
                if isinstance(part, dict) and part.get("type") == "text" else part for part in value]
    return bound_tool_result(value, max_chars=limit)


def _require_activity(call: ToolCall, tool: Any = None) -> Optional[str]:
    parameters = tool.parameters if tool is not None else None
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
