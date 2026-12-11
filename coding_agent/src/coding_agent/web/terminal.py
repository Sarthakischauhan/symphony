"""Routes the native terminal client needs beyond Symphony Web's: the command
catalog, slash commands, resumed history, tool cards and screens.

The terminal client draws what the Textual interface draws. Where Textual
builds its rows with Rich (code and diff views, meters, cards), these routes
build the same renderables and send them as styled rows (:func:`rows_of`), so
the client paints the same cells without re-implementing Rich. Logic that
decides what to show (history folding, tool cards) is the Textual code itself,
run without an app.
"""

from __future__ import annotations

import asyncio
import io
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from rich.console import Console, RenderableType
from rich.style import Style
from rich.text import Text

from coding_agent.commands.catalog import (
    SLASH_COMMANDS,
    effort_options_for_model,
    find_model,
    find_personality,
    model_options,
    model_supports_effort,
    personality_options,
)
from coding_agent.commands.extension_slash import COMMANDS, run_extension_slash
from coding_agent.config.config import ensure_spawn_settings

Row = list[dict[str, Any]]


# --- Rich renderables as styled rows -------------------------------------------------


def _color(color: Any) -> str | None:
    if color is None or color.is_default:
        return None
    triplet = color.get_truecolor()
    return f"#{triplet.red:02x}{triplet.green:02x}{triplet.blue:02x}"


def _style(style: Style | None) -> dict[str, Any]:
    if style is None:
        return {}
    out: dict[str, Any] = {}
    fg, bg = _color(style.color), _color(style.bgcolor)
    if style.reverse:
        fg, bg = bg, fg
    if fg:
        out["fg"] = fg
    if bg:
        out["bg"] = bg
    for key, flag in (("bold", style.bold), ("italic", style.italic), ("underline", style.underline),
                      ("strike", style.strike), ("dim", style.dim)):
        if flag:
            out[key] = True
    if style.link:
        out["link"] = style.link
    return out


def rows_of(renderable: RenderableType, width: int) -> list[Row]:
    """``renderable`` as Rich lays it out at ``width`` columns: one list of styled segments per row."""
    console = Console(width=max(1, width), color_system="truecolor", force_terminal=True, legacy_windows=False,
                      file=io.StringIO())
    options = console.options.update(width=max(1, width))
    rows: list[Row] = []
    for line in console.render_lines(renderable, options, pad=False, new_lines=False):
        row: Row = []
        for segment in line:
            if segment.control or not segment.text:
                continue
            style = _style(segment.style)
            if row and row[-1]["s"] == style:
                row[-1]["t"] += segment.text
            else:
                row.append({"t": segment.text, "s": style})
        rows.append(row)
    return rows


# --- request bodies -------------------------------------------------------------------


class CommandBody(BaseModel):
    command: str
    argument: str = ""
    width: int = Field(default=100, ge=1, le=1000)
    # The client's footer metrics, which /status reports as the Textual interface does.
    metrics: dict[str, Any] = Field(default_factory=dict)


class ToolBody(BaseModel):
    record: dict[str, Any]
    width: int = Field(default=100, ge=1, le=1000)
    view: int = 0
    wrap: bool = False


class ScreenBody(BaseModel):
    screen: str
    argument: str = ""
    columns: int = Field(default=100, ge=10, le=1000)
    rows: int = Field(default=30, ge=5, le=500)
    # What the page was showing (a tab, a highlighted row), as the page last sent it.
    state: dict[str, Any] = Field(default_factory=dict)
    action: str = ""


# --- effects a command sends back -------------------------------------------------------


def notice(text: str, tone: str = "info") -> dict[str, Any]:
    return {"type": "notice", "text": text, "tone": tone}


def update(text: str) -> dict[str, Any]:
    """A banner above the composer, as ``add_update`` shows."""
    return {"type": "update", "text": text}


def create_terminal_router(backend: Any) -> APIRouter:
    """Terminal routes over ``backend``, a CodingAgentBackend."""
    from coding_agent.web.backend import AgentStartError

    router = APIRouter()

    async def open_session(session_id: Optional[str], model: Optional[str]) -> Any:
        try:
            return await backend.open(session_id, model)
        except AgentStartError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    def live_for(session_id: str) -> Any:
        live = backend.sessions.get(str(session_id))
        if live is None:
            raise HTTPException(status_code=409, detail="Resume session first")
        return live

    @router.get("/api/sessions/{session_id}/catalog")
    def catalog(session_id: str) -> dict[str, Any]:
        """Slash commands (with the agent's addon commands), models, personalities and efforts, and what is in use."""
        agent = live_for(session_id).agent
        model = agent.harness.model_id
        extra = agent.user_addons.surface.slash_commands
        commands = [
            {"name": item.name, "usage": item.usage, "description": item.description, "argument": item.argument}
            for item in (*SLASH_COMMANDS, *extra)
        ]
        return {
            "commands": commands,
            "models": [vars(item) | {} for item in _models(agent)],
            "personalities": [vars(item) | {} for item in personality_options()],
            "efforts": [vars(item) | {} for item in effort_options_for_model(model)],
            "supports_effort": model_supports_effort(model),
            "current": {
                "model": model,
                "personality": agent.config.personality or "",
                "effort": agent.harness.reasoning_effort or "default",
            },
        }

    @router.post("/api/sessions/{session_id}/command")
    async def command(session_id: str, body: CommandBody) -> dict[str, Any]:
        """Run a slash command as the Textual interface's CommandManager does; what to show comes back as effects."""
        live = live_for(session_id)
        return {"effects": await _run_command(backend, live, open_session, body)}

    @router.get("/api/sessions/{session_id}/history")
    async def history(session_id: str) -> dict[str, Any]:
        """The saved conversation as the Textual interface restores it on resume."""
        live = live_for(session_id)
        return await _history(live.agent)

    @router.post("/api/sessions/{session_id}/close")
    async def close(session_id: str) -> dict[str, bool]:
        """Leave a session: stop its subagents, end its stream and release it for another window."""
        return {"closed": await backend.close(str(session_id))}

    files: dict[str, Any] = {}

    @router.get("/api/sessions/{session_id}/files")
    def file_matches(session_id: str, query: str = "", refresh: bool = False) -> list[dict[str, str]]:
        """Workspace files for an ``@`` mention, ranked as the Textual menu ranks them.

        The walk is kept between calls; ``refresh`` walks again, as the TUI
        does after a run may have changed the tree.
        """
        from coding_agent.tui.panels import WorkspaceFileIndex

        live_for(session_id)
        index = files.get("index")
        if index is None:
            index = files["index"] = WorkspaceFileIndex(backend.workspace)
        if refresh:
            index.invalidate()
        return [{"path": item.path, "description": item.description} for item in index.matches(query)[:200]]

    @router.post("/api/screen")
    async def picker(body: ScreenBody) -> dict[str, Any]:
        """Screens shown before a session is open: ``resume``, the ``symphony --resume`` picker."""
        from coding_agent.web.screens import resume_action

        if body.screen != "resume":
            raise HTTPException(status_code=404, detail=f"No screen {body.screen} outside a session")
        return await resume_action(backend.store, body.columns, body.rows, body.state, body.action)

    @router.post("/api/sessions/{session_id}/screen")
    async def screen_page(session_id: str, body: ScreenBody) -> dict[str, Any]:
        """A Textual modal screen as a page the client draws, or what closing it does (see ``screens``)."""
        from coding_agent.web.screens import screen

        live = live_for(session_id)
        return await screen(live.agent, backend.workspace, body.screen, body.argument, body.columns, body.rows,
                            body.state, body.action)

    @router.post("/api/sessions/{session_id}/tool")
    def tool(session_id: str, body: ToolBody) -> dict[str, Any]:
        """A finished tool call's card body and details drawer, from the Textual card for its record."""
        live_for(session_id)
        return _tool_views(body.record, body.width, body.view, body.wrap)

    return router


def _models(agent: Any) -> tuple[Any, ...]:
    return model_options(agent.registry.namespaces())


# --- slash commands ----------------------------------------------------------------------


async def _run_command(backend: Any, live: Any, open_session: Any, body: CommandBody) -> list[dict[str, Any]]:
    agent = live.agent
    command = body.command.lower().strip().lstrip("/")
    argument = body.argument.strip()
    model = agent.harness.model_id
    if command == "help":
        commands = (*SLASH_COMMANDS, *agent.user_addons.surface.slash_commands)
        if not model_supports_effort(model):
            commands = tuple(item for item in commands if item.name != "effort")
        lines = [f"{item.usage:<24} {item.description}" for item in commands]
        return [notice("Slash commands\n" + "\n".join(lines))]
    if command == "status":
        return [notice(_status(agent, body.metrics))]
    if command == "perf":
        from coding_agent.addons.persistence.jsonl import JsonlPersistence
        from coding_agent.commands.performance import RunPerformance

        performance = RunPerformance()
        store = agent.persistence
        if isinstance(store, JsonlPersistence):
            for event, payload in await store.load_events(session_id=agent.session_id):
                performance.observe(event, payload)
        return [notice(performance.report(agent.session_id))]
    if command == "addons":
        from coding_agent.addons.manager.report import addons_report

        runtime = agent.user_addons
        return [notice(addons_report(runtime.surface, runtime.hook_failures))]
    if command in {"installed", "extensions"} or (command in COMMANDS and not argument):
        return [{"type": "screen", "screen": "installed"}]
    if command == "effort":
        if not model_supports_effort(model):
            return [notice("The active model does not support effort settings.", "warning")]
        if not argument:
            return [{"type": "picker", "picker": "effort"}]
        efforts = effort_options_for_model(model)
        value = argument.lower()
        if value not in {option.id for option in efforts}:
            choices = ", ".join(option.id for option in efforts)
            return [notice(f"Unknown effort: {argument}. Choose: {choices}", "warning")]
        agent.harness.reasoning_effort = None if value == "default" else value
        label = next(option.label for option in efforts if option.id == value)
        return [update(f"Reasoning effort set to {label}")]
    if command == "reload":
        return await _reload(backend, live)
    if command in COMMANDS:
        outcome = await run_extension_slash(command, argument, backend.workspace, agent)
        return [notice(outcome.text, "info" if outcome.ok else "error")]
    if command == "new":
        return await _switch(backend, live, open_session, None, "New conversation · {short}", "success")
    if command == "fork":
        return await _fork(backend, live, open_session)
    if command == "model":
        if not argument:
            return [{"type": "picker", "picker": "model"}]
        return _select_model(agent, argument)
    if command == "personality":
        if not argument:
            return [{"type": "picker", "picker": "personality"}]
        selected = find_personality(argument, personality_options())
        if selected is None:
            return [notice(f"Unknown personality: {argument}. Run /personality to see the catalog.", "warning")]
        agent.config = ensure_spawn_settings(backend.workspace, overrides={"personality": selected.id})
        agent.apply_system_prompt()
        return [update(f"Personality set to {selected.label}")]
    if command == "compact":
        try:
            before, after = await agent.compact_conversation()
        except RuntimeError as exc:
            return [notice(f"Compact unavailable · {exc}", "warning")]
        if before == 0:
            return [notice("There is no saved conversation to compact.")]
        if before == after:
            return [notice(f"Context is already compact · {after} messages")]
        return [_chrome(agent)]
    if command == "addon":
        return [{"type": "prompt", "text": _addon_prompt(argument)}]
    if command == "resume":
        if not argument:
            return [{"type": "screen", "screen": "resume"}]
        return await _switch(backend, live, open_session, argument, "", "info", history=True)
    if command in {"context", "session", "learning", "diff", "usage", "dashboard", "theme", "login", "provider"}:
        return [{"type": "screen", "screen": "login" if command == "provider" else command, "argument": argument}]
    if agent.user_addons.surface.command(command) is not None:
        return [notice(await agent.user_addons.run_command(command, argument) or "")]
    return [notice(f"Unknown command: /{command}. Type /help to see commands.", "warning")]


def _status(agent: Any, metrics: dict[str, Any]) -> str:
    from core_ai import get_provider

    context = "unknown"
    limit, left = metrics.get("contextLimit"), metrics.get("contextLeft")
    if isinstance(limit, int) and isinstance(left, int):
        context = f"{left:,} / {limit:,} tokens left"
    model = agent.harness.model_id
    lines = ["Status", f"model     {model}"]
    if model_supports_effort(model):
        lines.append(f"effort    {agent.harness.reasoning_effort or 'default'}")
    lines.extend([
        f"personality {agent.config.personality or 'stock'}",
        f"approval  {agent.approval.approvals.mode}",
        f"session   {agent.session_id}",
        f"context   {context}",
        f"current   {int(metrics.get('tokensUsed') or 0):,} tokens",
        f"cumulative input   {int(metrics.get('cumulativeTokens') or 0):,} tokens",
    ])
    namespaces = agent.registry.namespaces()
    if namespaces:
        lines.append(f"providers {', '.join(get_provider(provider).label for provider in namespaces)}")
    return "\n".join(lines)


def _chrome(agent: Any) -> dict[str, Any]:
    """The footer's session numbers: the model, its context limit and the session's cost."""
    model = agent.harness.model_id
    costs = agent.session_costs(agent.session_id) if hasattr(agent, "session_costs") else {}
    return {
        "type": "chrome",
        "model": model,
        "context_limit": agent.harness.state.context_limit(model),
        "cost": float(sum(costs.values())) if isinstance(costs, dict) else 0.0,
    }


def _select_model(agent: Any, argument: str) -> list[dict[str, Any]]:
    from coding_agent.protocols.requests import switch_model

    selected = find_model(argument, _models(agent))
    if selected is None:
        return [notice(f"Unknown model: {argument}. Run /model to see available models.", "warning")]
    switch_model(agent, selected.id)
    if not model_supports_effort(selected.id):
        agent.harness.reasoning_effort = None
    return [_chrome(agent), update(f"Model switched to {selected.label} · {selected.id}")]


def _addon_prompt(argument: str) -> str:
    from coding_agent.extensions.roots import BUNDLED_SKILLS

    skill_path = BUNDLED_SKILLS / "addon-authoring" / "SKILL.md"
    prompt = (
        "Read the Symphony addon-authoring skill at the path below with read_file and follow it, then create or improve a "
        "user addon for this request. Use the supported addon API and user addon "
        "directory documented here. Do not modify Symphony's built-in source unless "
        "I explicitly ask.\n\n"
        f"{skill_path}"
    )
    if argument.strip():
        prompt += f"\n\nAddon request: {argument.strip()}"
    return prompt


async def _reload(backend: Any, live: Any) -> list[dict[str, Any]]:
    """Rebuild the session's agent from .env and user addons, keeping the session and the effort."""
    from coding_agent.addons.manager.tool_changes import tool_change_notice
    from coding_agent.agent import build_agent
    from coding_agent.commands.catalog import model_info
    from coding_agent.config.credentials import load_provider_env
    from coding_agent.protocols.commands import load_state

    previous = live.agent
    effort = previous.harness.reasoning_effort
    try:
        load_provider_env(backend.workspace)
        config = ensure_spawn_settings(backend.workspace)

        def build() -> Any:
            return build_agent(
                workspace=backend.workspace, model_id=previous.harness.model_id, session_id=previous.session_id,
                sink=live.sink, config=config, client=backend.client,
            )

        agent = await asyncio.to_thread(build)
        load_state(agent)
        model = agent.harness.model_id
        info = model_info(model)
        agent.harness.reasoning_effort = None if info is not None and not model_supports_effort(model) else effort
        before = previous.user_addons.surface.tool_names
        previous.dispose_user_addons()
        if previous.learning_loop is not None:
            previous.learning_loop.cancel()
        live.agent = agent
        live.sink.fields.bind(agent)
    except Exception as exc:
        # Shown to the person, as the TUI's reload does.
        return [notice(f"Reload failed · {exc}", "error")]
    surface = agent.user_addons.surface
    effects = [_chrome(agent), update("Configuration reloaded."), notice(f"Addons: {tool_change_notice(before, surface.tool_names)}")]
    effects.extend(notice(text, "warning") for text in surface.notices)
    return effects


async def _switch(backend: Any, live: Any, open_session: Any, session_id: Optional[str], message: str, tone: str,
                  *, history: bool = False) -> list[dict[str, Any]]:
    """Open ``session_id`` (a new one when None) in place of ``live``; the client follows the new stream."""
    model = live.agent.harness.model_id
    try:
        opened = await open_session(session_id, model if session_id is None else None)
    except HTTPException as exc:
        if exc.status_code == 409:
            return [notice("That conversation is open in another Symphony window.", "warning")]
        return [notice(str(exc.detail), "warning")]
    new_id = opened.lease.session_id
    if new_id != live.lease.session_id:
        await backend.close(live.lease.session_id)
    effect = {**_chrome(opened.agent), "type": "session", "session_id": new_id, "history": history}
    effects = [effect]
    if message:
        effects.append(notice(message.format(short=new_id[:8]), tone))
    return effects


async def _fork(backend: Any, live: Any, open_session: Any) -> list[dict[str, Any]]:
    from coding_agent.child_threads import ChildRunning, UnknownChild

    store = backend.store
    try:
        new_id, _selected = await store.fork_session(live.lease.session_id)
    except (ChildRunning, UnknownChild) as exc:
        return [notice(str(exc), "warning")]
    except (OSError, ValueError) as exc:
        missing = "not found" in str(exc)
        return [notice("No completed turn to fork from yet." if missing else f"Fork failed · {exc}",
                       "warning" if missing else "error")]
    return await _switch(backend, live, open_session, new_id, "Forked · {short}", "success", history=True)


# --- resumed history ------------------------------------------------------------------------


def _snapshot(entry: Any) -> dict[str, Any]:
    from coding_agent.tui.tool_views import ThoughtSnapshot

    if isinstance(entry, ThoughtSnapshot):
        return {"kind": "thought", "title": entry.title, "content": entry.content}
    record = entry.record
    return {
        "kind": "call",
        "id": entry.call_id,
        "name": entry.tool_name,
        "label": entry.label,
        "detail": entry.detail,
        "status": entry.status,
        "result": entry.result,
        "verb": entry.activity_verb,
        "reason": entry.activity_reason,
        "path": entry.path,
        "record": _record(record) if record is not None else None,
    }


def _record(record: Any) -> dict[str, Any]:
    summary = record.summary
    return {
        "call_id": record.call_id,
        "tool_name": record.tool_name,
        "arguments": record.arguments,
        "raw_arguments": record.raw_arguments,
        "result": record.result,
        "status": record.status,
        "exit_code": record.exit_code,
        "duration": record.duration,
        "summary": dict(summary) if summary is not None else None,
    }


def _history_item(widget: Any) -> dict[str, Any] | None:
    from coding_agent.tui.tool_views import CompletedRunSummary, ToolCallSummary, ToolCallWidget
    from coding_agent.tui.transcript import AssistantMessage, Notice, UserMessage

    if isinstance(widget, UserMessage):
        return {"kind": "user", "text": widget.message_text}
    if isinstance(widget, AssistantMessage):
        return {"kind": "assistant", "text": widget.message_text}
    if isinstance(widget, CompletedRunSummary):
        return {"kind": "summary", "verb": widget._verb, "duration": widget._duration,
                "entries": [_snapshot(entry) for entry in widget.entries]}
    if isinstance(widget, ToolCallSummary):
        return {"kind": "group", "entries": [_snapshot(entry) for entry in widget.entries]}
    if isinstance(widget, ToolCallWidget):
        return {"kind": "tool", "record": _record(widget.to_record()),
                "verb": widget.activity_verb, "reason": widget.activity_reason}
    if isinstance(widget, Notice):
        return {"kind": "notice", "text": str(getattr(widget, "notice_text", "")), "tone": str(getattr(widget, "tone", "info"))}
    return None


async def _history(agent: Any) -> dict[str, Any]:
    from core_harness import estimate_prompt_tokens

    from coding_agent.tui.history import _history_widgets

    messages, context_messages = await agent.persistence.load_resume(session_id=agent.session_id)
    store = agent.session_store
    events = await store.load_events(session_id=agent.session_id) if store is not None else []
    items = [item for item in map(_history_item, _history_widgets(messages, events)) if item is not None]
    _expand_interfaces(agent, items)
    chrome = _chrome(agent)
    chrome["tokens_used"] = estimate_prompt_tokens(context_messages)
    return {"items": items, "chrome": chrome}


def _expand_interfaces(agent: Any, items: list[dict[str, Any]]) -> None:
    """Give each generate_ui record the parts-only spec the client draws, as the live event did."""
    from coding_agent.tools.generate_ui import GenerateUiTool

    tool = next((tool for tool in getattr(agent, "tools", ()) if isinstance(tool, GenerateUiTool)), None)
    if tool is None:
        return
    records = [item["record"] for item in items if item.get("kind") == "tool" and item.get("record")]
    records += [entry["record"] for item in items for entry in item.get("entries", ())
                if entry.get("kind") == "call" and entry.get("record")]
    for record in records:
        arguments = record.get("arguments") or {}
        if record.get("tool_name") == "generate_ui" and isinstance(arguments.get("spec"), dict):
            try:
                record["ui"] = tool.catalog.expand(arguments["spec"])
            except ValueError:
                continue


# --- tool cards ------------------------------------------------------------------------------


def _tool_widget(record: dict[str, Any]) -> Any:
    from coding_agent.tui.tool_views import ToolCallRecord, make_tool_widget

    summary = record.get("summary")
    widget = make_tool_widget(str(record.get("call_id") or "tool"), str(record.get("tool_name") or "tool"))
    widget.restore(ToolCallRecord(
        call_id=str(record.get("call_id") or "tool"),
        tool_name=str(record.get("tool_name") or "tool"),
        arguments=dict(record.get("arguments") or {}),
        raw_arguments=str(record.get("raw_arguments") or ""),
        result=str(record.get("result") or ""),
        status=str(record.get("status") or "done"),
        summary=summary if isinstance(summary, dict) else None,
        exit_code=record.get("exit_code"),
        duration=record.get("duration"),
    ))
    return widget


def _tool_views(record: dict[str, Any], width: int, view: int, wrap: bool) -> dict[str, Any]:
    from rich.console import Group

    widget = _tool_widget(record)
    views = widget.detail_views()
    index = min(max(view, 0), max(len(views) - 1, 0))
    body_rows = views[index][1](wrap) if views else []
    request = widget.detail_request()
    facts = Text()
    for number, (fact, tint) in enumerate(widget.detail_facts()):
        if number:
            facts.append("   ")
        facts.append(fact, style=tint)
    return {
        "card": rows_of(Group(*widget._body_rows()), width),
        # Textual's Content renders through Rich (``__rich__``).
        "title": rows_of(widget.detail_title(), width),
        "request": rows_of(request, width) if request is not None else [],
        "facts": rows_of(facts, width) if facts.plain else [],
        "views": [name for name, _rows in views],
        "view": index,
        "body": rows_of(Group(*(body_rows or [Text("No details yet.")])), width),
        "plain": widget.detail_plain(),
    }


__all__ = ["create_terminal_router", "rows_of"]
