"""Textual TUI for the coding agent (core_harness control-plane driven).

Exports load on first use, so ``coding_agent.tui.__main__`` can build its
argument parser (``symphony --help``) without importing Textual.
"""

from __future__ import annotations

from coding_agent._lazy import resolve

# typing costs ~10 ms to import; the entry point runs through this module.
# Type checkers treat a module-level TYPE_CHECKING = False the same as typing's.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any

    from coding_agent.tui.app import CodingAgentApp, run_tui
    from coding_agent.tui.runtime import (
        ControlPlaneEvent,
        EventPresenter,
        HarnessEvent,
        TextualEventSink,
        UiRunState,
    )

_EXPORTS = {
    "CodingAgentApp": ("coding_agent.tui.app", "CodingAgentApp"),
    "run_tui": ("coding_agent.tui.app", "run_tui"),
    **{
        name: ("coding_agent.tui.runtime", name)
        for name in ("ControlPlaneEvent", "EventPresenter", "HarnessEvent", "TextualEventSink", "UiRunState")
    },
}

__all__ = [
    "CodingAgentApp",
    "ControlPlaneEvent",
    "EventPresenter",
    "HarnessEvent",
    "TextualEventSink",
    "UiRunState",
    "run_tui",
]


def __getattr__(name: str) -> Any:
    return resolve(globals(), name, _EXPORTS)
