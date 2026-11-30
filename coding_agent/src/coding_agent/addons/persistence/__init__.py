"""Coding-agent persistence backends.

Exports load on first use, so the TUI can claim its session lease without
loading the JSONL backend (and core_harness) before its first paint.
"""

from __future__ import annotations

from coding_agent._lazy import resolve

# typing costs ~10 ms to import; type checkers treat a module-level
# TYPE_CHECKING = False the same as typing's.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any

    from coding_agent.addons.persistence.collection import (
        COLLECTABLE_EVENT_TYPES,
        TERMINAL_EVENT_TYPES,
        apply_collection,
        collectable_from_events,
        collected_keys,
        event_key,
        is_collectable_event,
        is_collected,
    )
    from coding_agent.addons.persistence.active import (
        ActiveSession,
        SessionLease,
        active_dir,
        active_session_ids,
        claim_session,
        list_active,
    )
    from coding_agent.addons.persistence.jsonl import JsonlPersistence, SessionSummary, sessions_dir

_EXPORTS = {
    "COLLECTABLE_EVENT_TYPES": ("coding_agent.addons.persistence.collection", "COLLECTABLE_EVENT_TYPES"),
    "TERMINAL_EVENT_TYPES": ("coding_agent.addons.persistence.collection", "TERMINAL_EVENT_TYPES"),
    "apply_collection": ("coding_agent.addons.persistence.collection", "apply_collection"),
    "collectable_from_events": ("coding_agent.addons.persistence.collection", "collectable_from_events"),
    "collected_keys": ("coding_agent.addons.persistence.collection", "collected_keys"),
    "event_key": ("coding_agent.addons.persistence.collection", "event_key"),
    "is_collectable_event": ("coding_agent.addons.persistence.collection", "is_collectable_event"),
    "is_collected": ("coding_agent.addons.persistence.collection", "is_collected"),
    "ActiveSession": ("coding_agent.addons.persistence.active", "ActiveSession"),
    "SessionLease": ("coding_agent.addons.persistence.active", "SessionLease"),
    "active_dir": ("coding_agent.addons.persistence.active", "active_dir"),
    "active_session_ids": ("coding_agent.addons.persistence.active", "active_session_ids"),
    "claim_session": ("coding_agent.addons.persistence.active", "claim_session"),
    "list_active": ("coding_agent.addons.persistence.active", "list_active"),
    "JsonlPersistence": ("coding_agent.addons.persistence.jsonl", "JsonlPersistence"),
    "SessionSummary": ("coding_agent.addons.persistence.jsonl", "SessionSummary"),
    "sessions_dir": ("coding_agent.addons.persistence.jsonl", "sessions_dir"),
}

__all__ = [
    "ActiveSession",
    "COLLECTABLE_EVENT_TYPES",
    "JsonlPersistence",
    "SessionLease",
    "SessionSummary",
    "TERMINAL_EVENT_TYPES",
    "active_dir",
    "active_session_ids",
    "apply_collection",
    "claim_session",
    "collectable_from_events",
    "collected_keys",
    "event_key",
    "is_collectable_event",
    "is_collected",
    "list_active",
    "sessions_dir",
]


def __getattr__(name: str) -> Any:
    return resolve(globals(), name, _EXPORTS)
