"""``/mcp`` with an action: manage servers, and watch the events they send."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any, NoReturn

from core_harness.mcp_client.events import EventsUnsupported
from core_harness.mcp_client.manager import McpManager, describe_error
from core_harness.mcp_client.subscriptions import TERMINAL_ONLY, EventSubscriptions, SubscriptionError

from coding_agent.commands.mcp_report import STATE_LABELS, event_types_report, servers_report, watching_report

USAGE = (
    "Usage: /mcp [reload | login|logout|reconnect|events <server> | watching | unwatch <id or event>]\n"
    "       /mcp watch <server> <event> [key=value ...] [-- what to do]"
)
WATCH_USAGE = "Usage: /mcp watch <server> <event> [key=value ...] [-- what to do]"
EVENT_ACTIONS = frozenset({"events", "watch", "watching", "unwatch"})
_PAIRS = {"[": "]", "{": "}"}


async def run_mcp_command(
    manager: McpManager,
    argument: str,
    *,
    wait: float = 15.0,
    reload: Callable[[], Awaitable[str]] | None = None,
    subscriptions: EventSubscriptions | None = None,
) -> str:
    action, _, name = argument.strip().partition(" ")
    action, name = action.lower(), name.strip()
    if action in EVENT_ACTIONS:
        try:
            return await _run_event_command(manager, subscriptions, action, name, wait)
        except SubscriptionError as exc:
            return str(exc)
    if action == "reload":
        if name or reload is None:
            return USAGE
        return await reload()
    if not action:
        manager.start()
        await manager.wait_settled(wait)
        return servers_report(manager.summaries())
    if action not in {"login", "logout", "reconnect"} or not name:
        return USAGE
    if manager.get(name) is None:
        return _unknown_server(manager, name)
    if action == "logout":
        removed = manager.logout(name)
        await manager.reconnect(name)
        return f"Signed out of {name}." if removed else f"No saved sign-in for {name}."
    if action == "login":
        try:
            status = await manager.login(name)
        except ValueError as exc:
            return str(exc)
    else:
        await manager.reconnect(name)
        status = await manager.get(name).wait_settled(wait)  # type: ignore[union-attr]
    detail = f" · {len(status.tools)} tools" if status.state == "connected" else (
        f" · {status.error}" if status.error else ""
    )
    return f"{name}: {STATE_LABELS.get(status.state, status.state)}{detail}"


async def _run_event_command(
    manager: McpManager, subscriptions: EventSubscriptions | None, action: str, rest: str, wait: float
) -> str:
    if action == "events":
        return await _event_types(manager, rest) if rest else USAGE
    if subscriptions is None or not subscriptions.live:
        return TERMINAL_ONLY
    if action == "watching":
        return watching_report(subscriptions.rows())
    if action == "unwatch":
        return f"Stopped watching {(await subscriptions.remove(rest)).label}." if rest else USAGE
    server, event, arguments, message = parse_watch(rest)
    if manager.get(server) is None:
        return _unknown_server(manager, server)
    row = await subscriptions.add(server, event, arguments, message, wait=wait)
    lines = [f"Watching {server} · {event} (id {row['id']}). "
             "Each event starts a run in this conversation while it is open."]
    if row["state"] != "listening":
        lines.append(f"Not listening yet · {row['trouble'] or 'still connecting'}")
    if not row["message"]:
        lines.append("You gave no instructions. To say what to do, unwatch it and watch again with: -- what to do")
    return "\n".join(lines)


async def _event_types(manager: McpManager, server: str) -> str:
    if manager.get(server) is None:
        return _unknown_server(manager, server)
    connection = await manager.ready(server)
    status = connection.status
    if status.state != "connected":
        return f"{server}: {STATE_LABELS.get(status.state, status.state)}{f' · {status.error}' if status.error else ''}"
    if not connection.supports_events:
        return f"{server} does not send events."
    try:
        return event_types_report(server, await connection.event_types(refresh=True))
    except EventsUnsupported as exc:
        return f"{server}: {exc}"
    except Exception as exc:
        return f"{server} could not list its events: {describe_error(exc)}"


def parse_watch(text: str) -> tuple[str, str, dict[str, Any], str]:
    words, message = _words(text)
    if len(words) < 2:
        raise SubscriptionError(WATCH_USAGE)
    server, event, *filters = words
    if "=" in event:
        raise SubscriptionError(WATCH_USAGE)
    values: dict[str, list[Any]] = {}
    for word in filters:
        name, equals, value = word.partition("=")
        if not name or not equals:
            raise SubscriptionError(f"{word!r} is not a filter. Write filters as key=value, and what to do after --")
        values.setdefault(name, []).append(_value(value))
    return server, event, {name: found[0] if len(found) == 1 else found for name, found in values.items()}, message


def _words(text: str) -> tuple[list[str], str]:
    words: list[str] = []
    word, quote, closers, escaped = "", "", "", False
    for index, char in enumerate(text):
        if quote:
            word += char
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
        elif char.isspace() and not closers:
            if word == "--":
                return words, text[index:].strip()
            if word:
                words.append(word)
            word = ""
        else:
            starts_value = not word or word.endswith("=")
            if char == '"' and (closers or starts_value) or char == "'" and not closers and starts_value:
                quote = char
            elif char in _PAIRS and (closers or starts_value):
                closers = _PAIRS[char] + closers
            elif closers and char == closers[0]:
                closers = closers[1:]
            word += char
    if quote or closers:
        raise SubscriptionError(f"A filter is missing its closing {quote or closers[0]}")
    return [*words, word] if word not in {"", "--"} else words, ""


def _value(text: str) -> Any:
    if len(text) > 1 and text[0] == text[-1] == "'":
        return text[1:-1]
    try:
        return json.loads(text, parse_constant=_not_json)
    except ValueError:
        return text


def _not_json(name: str) -> NoReturn:
    raise ValueError(f"{name} is not JSON")


def _unknown_server(manager: McpManager, name: str) -> str:
    known = ", ".join(sorted(manager.names())) or "none configured"
    return f"No MCP server named {name!r} (servers: {known})."
