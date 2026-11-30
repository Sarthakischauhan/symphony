"""TUI runtime: run state, events, control plane, and subagents.

Exports load on first use: the app mixes in the turn and subagent surfaces at
import, and builds the event sink and presenter with the agent.
"""

from __future__ import annotations

from coding_agent._lazy import resolve

# typing costs ~10 ms to import; type checkers treat a module-level
# TYPE_CHECKING = False the same as typing's.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any

    from coding_agent.tui.runtime.sink import ControlPlaneEvent, HarnessEvent, TextualEventSink
    from coding_agent.tui.runtime.events import EventPresenter, TranscriptView
    from coding_agent.tui.runtime.state import RunMetrics, UiRunState
    from coding_agent.tui.runtime.subagent import SubagentRecord, SubagentScreen, SubagentWidget

_EXPORTS = {
    "ControlPlaneEvent": ("coding_agent.tui.runtime.sink", "ControlPlaneEvent"),
    "HarnessEvent": ("coding_agent.tui.runtime.sink", "HarnessEvent"),
    "TextualEventSink": ("coding_agent.tui.runtime.sink", "TextualEventSink"),
    "EventPresenter": ("coding_agent.tui.runtime.events", "EventPresenter"),
    "TranscriptView": ("coding_agent.tui.runtime.events", "TranscriptView"),
    "RunMetrics": ("coding_agent.tui.runtime.state", "RunMetrics"),
    "UiRunState": ("coding_agent.tui.runtime.state", "UiRunState"),
    "SubagentRecord": ("coding_agent.tui.runtime.subagent", "SubagentRecord"),
    "SubagentScreen": ("coding_agent.tui.runtime.subagent", "SubagentScreen"),
    "SubagentWidget": ("coding_agent.tui.runtime.subagent", "SubagentWidget"),
}

__all__ = [
    "ControlPlaneEvent",
    "EventPresenter",
    "HarnessEvent",
    "RunMetrics",
    "SubagentRecord",
    "SubagentScreen",
    "SubagentWidget",
    "TextualEventSink",
    "TranscriptView",
    "UiRunState",
]


def __getattr__(name: str) -> Any:
    return resolve(globals(), name, _EXPORTS)
