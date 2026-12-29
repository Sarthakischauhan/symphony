
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from core_ai.content import text_from_content
from core_harness.context import is_turn_context

from coding_agent.addons.artifacts.store import Manifest
from coding_agent.addons.persistence.collection import COLLECTABLE_EVENT_TYPES, is_collected
from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.mcp_client.report import EVENT_ITEM, event_headline
from coding_agent.tui.chrome import ArtifactEntry, SessionChrome, artifact_key
from coding_agent.tui.events import _duration
from coding_agent.tui.images import display_from_content
from coding_agent.tui.tools import choose_completion_verb
from coding_agent.tui.transcript import LazyRow, Notice, RunSummary, UserMessage
from coding_agent.tui.widgets.call import (
    CompletedRunSummary,
    NoticeSnapshot,
    ThoughtSnapshot,
    ToolCallSnapshot,
    ToolCallSummary,
    ToolCallWidget,
    snapshot_from_call,
)
from core_harness import COMPACTED_CONTEXT_MARK, estimate_prompt_tokens, parse_envelope

if TYPE_CHECKING:
    from coding_agent.agent import CodingAgent


HISTORY_EVENTS = COLLECTABLE_EVENT_TYPES | {
    "run_started", "run_completed", "run_completed_meta", "run_summary",
    "reasoning_completed", "thought_completed",
}


class HistoryView(Protocol):
    _tools: dict[str, ToolCallWidget]

    @property
    def is_running(self) -> bool: ...

    def reset_session_chrome(self, session: SessionChrome) -> None: ...


async def load_session_history(agent: CodingAgent, view: HistoryView) -> list[Any] | None:
    messages, context_messages = await agent.persistence.load_resume(session_id=agent.session_id)
    store = agent.session_store
    events = []
    if isinstance(store, JsonlPersistence):
        events = await store.load_events(session_id=agent.session_id, kinds=HISTORY_EVENTS)
    elif store is not None:
        events = await store.load_events(session_id=agent.session_id)
    if not view.is_running:
        return None
    context_limit = agent.harness.state.context_limit(agent.harness.model_id)
    view.reset_session_chrome(
        SessionChrome(
            context_limit=context_limit,
            tokens_used=estimate_prompt_tokens(context_messages),
            costs=agent.session_costs(agent.session_id),
            artifacts=session_artifacts(agent),
        )
    )
    restored = _history_widgets(messages, events)
    view._tools.update((widget.call_id, widget) for widget in restored if isinstance(widget, ToolCallWidget))
    return restored


def session_artifacts(agent: CodingAgent) -> dict[Path, ArtifactEntry]:
    if agent.artifacts is None:
        return {}
    store = agent.artifacts
    from coding_agent.protocols.requests import artifact_list

    reply = artifact_list(agent, "tui-resume", agent.session_id)
    rows = reply.get("artifacts")
    found: dict[Path, ArtifactEntry] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        manifest = Manifest.from_json(row)
        detail = f"{manifest.kind.value} · v{manifest.version}"
        try:
            path = store.file(agent.session_id, manifest.id, manifest.entry)
        except (KeyError, ValueError, OSError):
            continue
        found[artifact_key(path)] = (manifest.title, detail, path)
    return found


def _history_widgets(
    messages: list[Any],
    events: list[tuple[str, dict[str, Any]]] | None = None,
) -> list[Any]:
    from coding_agent.tui.transcript import AssistantMessage
    from coding_agent.tui.widgets.call import make_tool_widget

    events = [
        (kind, payload) for kind, payload in events or []
        if not payload.get("parent_id") or kind.startswith("agent_")
    ]
    notifications, job_results = _completion_notifications(messages, events)
    restored: list[Any] = []
    previous_recap: LazyRow | None = None
    pending: dict[str, dict[str, Any]] = {}
    batch: list[ToolCallSnapshot | ThoughtSnapshot] = []
    thoughts = _thoughts_from_events(events or [])
    event_calls = _tool_fields_from_events(events or [])
    codemode_children = _codemode_children_from_events(events or [])
    collected_runs = _collected_run_ids(events or [])
    run_completions_by_id, run_completions = _run_completions_from_events(events or [])
    recaps = _turn_recaps_from_events(events)
    current_run: list[Any] = []
    collecting = False
    active_run_id = ""

    def flush_batch() -> None:
        if not batch:
            return
        summary = LazyRow(ToolCallSummary, (tuple(batch),))
        if collecting:
            current_run.append(summary)
        else:
            restored.append(summary)
        batch.clear()

    def add_snapshot(snapshot: ToolCallSnapshot | ThoughtSnapshot) -> None:
        batch.append(snapshot)

    def flush_run() -> None:
        nonlocal collecting, active_run_id
        flush_batch()
        if current_run:
            completion = _pop_run_completion(active_run_id, run_completions_by_id, run_completions)
            restored.extend(_fold_collected_run(current_run, **completion))
            current_run.clear()
        collecting = False
        active_run_id = ""

    def add_visible(widget: Any) -> None:
        if collecting:
            current_run.append(widget)
        else:
            restored.append(widget)

    def add_call(fields: dict[str, Any]) -> None:
        nonlocal collecting, active_run_id
        run_id = str(fields.get("run_id") or "")
        if collected_runs and run_id and run_id != active_run_id:
            flush_run()
            active_run_id = run_id
        if collected_runs == {""}:
            collecting = True
        elif collected_runs:
            collecting = bool(run_id and run_id in collected_runs)
        arguments = fields.get("arguments") or {}
        if collecting and fields["tool_name"] == "bash" and not arguments.get("background"):
            flush_batch()
            add_visible(snapshot_from_call(**{key: value for key, value in fields.items() if key != "run_id"}))
            return
        if fields["tool_name"] in {"spawn_agent", "bash"}:
            flush_batch()
            widget = make_tool_widget(str(fields["call_id"]), str(fields["tool_name"]))
            widget.set_arguments(arguments, str(fields.get("raw_arguments") or ""))
            result = str(fields.get("result") or "")
            job = re.search(r"started background job ([A-Za-z0-9_-]+)", result)
            if job and job.group(1) in job_results:
                result = job_results[job.group(1)]
            widget.set_result(result)
            if fields.get("status") == "failed":
                widget.status = "failed"
            add_visible(widget)
        else:
            add_snapshot(snapshot_from_call(**{key: value for key, value in fields.items() if key != "run_id"}))

    def add_codemode_children(parent_call_id: str) -> None:
        for child_id in codemode_children.pop(parent_call_id, ()):
            child_fields = event_calls.pop(child_id, None)
            if child_fields is not None:
                add_call({"status": "done", **child_fields})

    for index, message in enumerate(messages):
        if index in notifications:
            continue
        if message.role == "user":
            if text_from_content(message.content).startswith(COMPACTED_CONTEXT_MARK) or is_turn_context(message):
                continue
            envelope = parse_envelope(text_from_content(message.content))
            if envelope is not None:
                attributes, body = envelope
                if attributes.get("kind") == EVENT_ITEM:
                    headline = event_headline(body)
                else:
                    headline = body.strip().splitlines()[0] if body.strip() else attributes.get("kind", "inbox")
                add_visible(LazyRow(Notice, (headline,)))
                continue
            flush_run()
            pending.clear()
            text, images = display_from_content(message.content)
            restored.append(LazyRow(UserMessage, (text,), {"images": images}))
            collecting = bool(collected_runs)
        elif message.role == "assistant":
            content = text_from_content(message.content)
            calls = [_call_fields(call) for call in message.tool_calls or []]
            for fields in calls:
                call_id = str(fields["call_id"])
                fields = _merge_call_fields(fields, event_calls.get(call_id, {}))
                run_id = str(fields.get("run_id") or "")
                if collected_runs and run_id and run_id != active_run_id:
                    flush_run()
                    active_run_id = run_id
                if collected_runs == {""}:
                    collecting = True
                elif collected_runs:
                    collecting = bool(run_id and run_id in collected_runs)
            if content:
                flush_batch()
                add_visible(LazyRow(AssistantMessage, (content,)))
            if thoughts:
                add_snapshot(thoughts.pop(0))
            for fields in calls:
                call_id = str(fields["call_id"])
                pending[call_id] = _merge_call_fields(fields, event_calls.pop(call_id, {}))
            if content and not calls and index in recaps:
                answer, recap = recaps[index]
                if answer == content:
                    flush_run()
                    if previous_recap is not None:
                        restored.remove(previous_recap)
                    previous_recap = LazyRow(RunSummary, (recap,), {
                        "label": "Turn recap", "event_type": "turn_recap",
                    })
                    restored.append(previous_recap)
        elif message.role == "tool":
            call_id = str(message.tool_call_id or "")
            fields = pending.pop(call_id, None) or event_calls.pop(call_id, None) or {
                "call_id": call_id or "history-tool",
                "tool_name": "tool",
                "arguments": {},
                "raw_arguments": "",
            }
            result = text_from_content(message.content)
            add_call({
                **fields,
                "result": result,
                "status": "failed" if result.startswith("error:") else "done",
            })
            add_codemode_children(call_id)

    for fields in pending.values():
        add_call({"status": "done", **fields})
        add_codemode_children(str(fields.get("call_id") or ""))
    flush_run()
    return restored


def _completion_notifications(
    messages: list[Any], events: list[tuple[str, dict[str, Any]]],
) -> tuple[set[int], dict[str, str]]:
    children = {
        str(payload["child_id"]) for kind, payload in events
        if kind == "agent_spawned" and payload.get("child_id")
    }
    jobs: set[str] = set()
    tool_results = {str(message.tool_call_id): message for message in messages if message.role == "tool"}
    for message in messages:
        if message.role == "assistant":
            for call in message.tool_calls or []:
                fields = _call_fields(call)
                if fields["tool_name"] != "spawn_agent":
                    continue
                result = tool_results.get(fields["call_id"])
                if result is None:
                    continue
                try:
                    child = json.loads(text_from_content(result.content))
                except (ValueError, TypeError):
                    continue
                if isinstance(child, dict) and child.get("child_id"):
                    children.add(str(child["child_id"]))
        if message.role == "tool":
            match = re.match(r"started background job ([A-Za-z0-9_-]+)\nlog: ", text_from_content(message.content))
            if match:
                jobs.add(match.group(1))
    hidden: set[int] = set()
    results: dict[str, str] = {}
    for index, message in enumerate(messages):
        if message.role != "user":
            continue
        text = text_from_content(message.content)
        envelope = parse_envelope(text)
        text = envelope[1] if envelope is not None else text
        child = re.match(r"Subagent .+ \(([^()]+)\) (?:completed|failed|cancelled|interrupted)\.\n", text)
        job = re.match(r"Background job ([A-Za-z0-9_-]+) .+ after [\d.]+s\. Last output:\n", text)
        if child and child.group(1) in children:
            hidden.add(index)
        elif job and job.group(1) in jobs and "\nFull log: " in text:
            hidden.add(index)
            results[job.group(1)] = text
    return hidden, results


def _thoughts_from_events(events: list[tuple[str, dict[str, Any]]]) -> list[ThoughtSnapshot]:
    thoughts: list[ThoughtSnapshot] = []
    for event_type, payload in events:
        if event_type not in {"reasoning_completed", "thought_completed"}:
            continue
        content = str(payload.get("text") or payload.get("content") or "").strip()
        if not content:
            continue
        title = str(payload.get("title") or "Thought").strip() or "Thought"
        thoughts.append(ThoughtSnapshot(title=title, content=content))
    return thoughts


def _collected_run_ids(events: list[tuple[str, dict[str, Any]]]) -> set[str]:
    collected = [
        payload for event_type, payload in events
        if event_type in COLLECTABLE_EVENT_TYPES and is_collected(payload)
    ]
    if not collected:
        return set()
    if any(not payload.get("run_id") for payload in collected):
        return {""}
    return {str(payload["run_id"]) for payload in collected}


def _tool_fields_from_events(
    events: list[tuple[str, dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    calls: dict[str, dict[str, Any]] = {}
    for event_type, payload in events:
        if event_type not in {"tool_call_started", "tool_execution_started", "tool_execution_completed", "agent_spawned"}:
            continue
        call_id = str(payload.get("tool_call_id") or "")
        if not call_id:
            continue
        current = calls.setdefault(
            call_id,
            {
                "call_id": call_id,
                "tool_name": "tool",
                "arguments": {},
                "raw_arguments": "",
                "run_id": "",
            },
        )
        tool_name = str(payload.get("tool_name") or "")
        if tool_name:
            current["tool_name"] = tool_name
        arguments = payload.get("arguments")
        if isinstance(arguments, dict) and arguments:
            current["arguments"] = dict(arguments)
            current["raw_arguments"] = json.dumps(arguments, ensure_ascii=False)
        run_id = str(payload.get("run_id") or "")
        if run_id:
            current["run_id"] = run_id
        if event_type == "agent_spawned":
            call_id = str(payload.get("tool_call_id") or "")
            if call_id:
                calls.setdefault(call_id, {
                    "call_id": call_id,
                    "tool_name": "spawn_agent",
                    "arguments": {},
                    "raw_arguments": "",
                    "run_id": "",
                })["run_id"] = str(payload.get("run_id") or calls[call_id]["run_id"])
            continue
        if event_type == "tool_execution_completed":
            result = payload.get("result")
            if result:
                current["result"] = str(result)
            status = str(payload.get("status") or "")
            if status in {"error", "cancelled", "timeout"}:
                current["status"] = "failed"
            elif status:
                current["status"] = "done"
    return calls


def _codemode_children_from_events(
    events: list[tuple[str, dict[str, Any]]],
) -> dict[str, list[str]]:
    children: dict[str, list[str]] = {}
    active: dict[str, list[str]] = {}
    for event_type, payload in events:
        if event_type not in {"tool_execution_started", "tool_execution_completed"}:
            continue
        call_id = str(payload.get("tool_call_id") or "")
        if not call_id:
            continue
        run_id = str(payload.get("run_id") or "")
        tool_name = str(payload.get("tool_name") or "")
        stack = active.setdefault(run_id, [])
        if event_type == "tool_execution_started" and tool_name == "codemode":
            if call_id not in stack:
                stack.append(call_id)
            continue
        if event_type == "tool_execution_completed" and call_id in stack:
            stack.remove(call_id)
            continue
        if stack:
            nested = children.setdefault(stack[-1], [])
            if call_id not in nested:
                nested.append(call_id)
    return children


def _merge_call_fields(preferred: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    merged = dict(fallback)
    for key, value in preferred.items():
        if value in ("", None, {}, []) or key == "tool_name" and value == "tool":
            continue
        merged[key] = value
    return merged


def _turn_recaps_from_events(
    events: list[tuple[str, dict[str, Any]]],
) -> dict[int, tuple[str, str]]:
    completed = {
        str(payload["run_id"]): str(payload["output_text"])
        for kind, payload in events
        if kind == "run_completed" and payload.get("run_id") and payload.get("output_text")
    }
    recaps: dict[int, tuple[str, str]] = {}
    for kind, payload in events:
        if kind != "run_summary" or payload.get("kind") != "turn_recap":
            continue
        index = payload.get("message_index")
        answer = completed.get(str(payload.get("run_id")))
        summary = str(payload.get("summary") or "").strip()
        if type(index) is int and index >= 0 and answer and summary:
            recaps.setdefault(index, (answer, summary))
    return recaps


def _run_completions_from_events(
    events: list[tuple[str, dict[str, Any]]],
) -> tuple[dict[str, dict[str, str]], list[tuple[str, dict[str, str]]]]:
    by_id: dict[str, dict[str, str]] = {}
    ordered: list[tuple[str, dict[str, str]]] = []
    started: dict[str, float] = {}
    fallback_started: float | None = None
    for event_type, payload in events:
        run_id = str(payload.get("run_id") or "")
        if event_type == "run_started":
            ts = payload.get("ts")
            if isinstance(ts, (int, float)):
                if run_id:
                    started[run_id] = float(ts)
                else:
                    fallback_started = float(ts)
            continue
        if event_type not in {"run_completed", "run_completed_meta"}:
            continue
        duration = str(payload.get("duration") or "").strip()
        stored = payload.get("elapsed_seconds")
        if not duration and isinstance(stored, (int, float)):
            duration = _duration(float(stored))
        if not duration and event_type == "run_completed":
            start = started.get(run_id, fallback_started)
            end = payload.get("ts")
            if isinstance(start, (int, float)) and isinstance(end, (int, float)):
                duration = _duration(max(0.0, float(end) - float(start)))
        verb = str(payload.get("completion_verb") or "").strip()
        if event_type == "run_completed_meta":
            current = by_id.get(run_id) if run_id else (ordered[-1][1] if ordered else None)
            if current is not None:
                if verb:
                    current["verb"] = verb
                if duration:
                    current["duration"] = duration
                continue
        entry = {"verb": verb, "duration": duration}
        if run_id:
            by_id[run_id] = entry
        ordered.append((run_id, entry))
    return by_id, ordered


def _pop_run_completion(
    run_id: str,
    by_id: dict[str, dict[str, str]],
    ordered: list[tuple[str, dict[str, str]]],
) -> dict[str, str]:
    if run_id and run_id in by_id:
        entry = by_id.pop(run_id)
        for index, (item_id, item) in enumerate(ordered):
            if item_id == run_id and item is entry:
                ordered.pop(index)
                break
        return entry
    if not run_id and ordered:
        item_id, entry = ordered.pop(0)
        if item_id and by_id.get(item_id) is entry:
            by_id.pop(item_id, None)
        return entry
    return {}


def _folds_on_completion(item: Any) -> bool:
    from coding_agent.tui.widgets.bash import BashToolWidget
    from coding_agent.tui.widgets.call import ToolCallWidget
    from coding_agent.tui.widgets.patch import PatchDiffWidget

    return isinstance(item, ToolCallWidget) and (
        not item.keep_in_transcript
        or isinstance(item, PatchDiffWidget)
        or isinstance(item, BashToolWidget) and not item.arguments.get("background")
    )


def _fold_collected_run(
    items: list[Any],
    *,
    verb: str = "",
    duration: str = "",
) -> list[Any]:
    from coding_agent.tui.transcript import AssistantMessage

    entries: list[ToolCallSnapshot | ThoughtSnapshot | NoticeSnapshot] = []
    assistants: list[Any] = []
    cards: list[Any] = []
    for item in items:
        kind = item.kind if isinstance(item, LazyRow) else None
        if kind is AssistantMessage:
            assistants.append(item)
        elif kind is ToolCallSummary:
            entries.extend(item.args[0])
        elif kind is Notice and item.args:
            tone = str(item.args[1]) if len(item.args) > 1 else str(item.kwargs.get("tone") or "info")
            if tone != "error":
                entries.append(NoticeSnapshot(str(item.args[0]), tone=tone))
            else:
                cards.append(item)
        elif isinstance(item, ToolCallSnapshot):
            entries.append(item)
        elif _folds_on_completion(item):
            entries.append(item.snapshot())
        else:
            cards.append(item)
    folded: list[Any] = list(cards)
    if entries:
        summary = {"verb": verb or choose_completion_verb(), "duration": duration}
        folded.append(LazyRow(CompletedRunSummary, (tuple(entries),), summary))
    if assistants:
        folded.append(assistants[-1])
    elif not folded:
        folded.extend(items)
    return folded


def _call_fields(call: Any) -> dict[str, Any]:
    function = call.get("function") or {}
    raw = function.get("arguments") or call.get("arguments") or ""
    try:
        args = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        args = {}
    if not isinstance(args, dict):
        args = {}
    return {
        "call_id": str(call.get("id") or "history-tool"),
        "run_id": "",
        "tool_name": str(function.get("name") or call.get("name") or "tool"),
        "arguments": args,
        "raw_arguments": raw if isinstance(raw, str) else "",
    }
