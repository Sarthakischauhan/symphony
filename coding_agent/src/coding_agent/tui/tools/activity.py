from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping

_ACTIVITY_KEYS = ("activity", "verb", "reason", "goal", "group")


@dataclass(frozen=True)
class Activity:
    verb: str = ""
    reason: str = ""
    group: str = ""


def parse_activity(activity: Mapping[str, Any] | str | None) -> Activity:
    if isinstance(activity, str):
        return Activity(reason=_activity_text(activity))
    if not isinstance(activity, Mapping):
        return Activity()
    return Activity(
        verb=_activity_text(activity.get("verb")),
        reason=_activity_text(activity.get("reason") or activity.get("goal")),
        group=_activity_text(activity.get("group")),
    )


def take_activity(arguments: dict[str, Any]) -> Activity:
    nested = arguments.pop("activity", None)
    parsed = parse_activity(nested)
    verb = parsed.verb or _activity_text(arguments.pop("verb", None))
    reason = parsed.reason or _activity_text(
        arguments.pop("reason", None) or arguments.pop("goal", None)
    )
    group = parsed.group or _activity_text(arguments.pop("group", None))
    return Activity(verb=verb, reason=reason, group=group)


def strip_activity_json(raw: str) -> str:
    if not raw:
        return raw
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    if not isinstance(parsed, dict):
        return raw
    for key in _ACTIVITY_KEYS:
        parsed.pop(key, None)
    return json.dumps(parsed, separators=(",", ":"))


def _activity_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""
