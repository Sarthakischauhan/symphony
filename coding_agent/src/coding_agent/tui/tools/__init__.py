"""Tool-call widgets and image attachments for the TUI.

Exports load on first use: the composer needs image attachments at first paint, not the tool-call widgets.
"""

from __future__ import annotations

from coding_agent._lazy import resolve

# typing costs ~10 ms to import; type checkers treat a module-level
# TYPE_CHECKING = False the same as typing's.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any

    from coding_agent.tui.tools.calls import (
        BashToolHeader,
        BashToolWidget,
        GenerateImageWidget,
        PatchDiffWidget,
        ReadFileWidget,
        ToolCallWidget,
        diff_stats,
        make_tool_widget,
        make_unified_diff,
    )
    from coding_agent.tui.tools.modal import ToolCallModal
    from coding_agent.tui.tools.images import (
        IMAGE_MARKER_RE,
        ImageAttachment,
        ImageModal,
        build_user_content,
        display_from_content,
        dropped_image_paths,
        image_summary,
    )
    from coding_agent.tui.tools.snapshots import (
        CompletedRunSummary,
        ToolCallSnapshot,
        ToolCallSummary,
        snapshot_from_call,
    )

_EXPORTS = {
    "BashToolHeader": ("coding_agent.tui.tools.calls", "BashToolHeader"),
    "BashToolWidget": ("coding_agent.tui.tools.calls", "BashToolWidget"),
    "GenerateImageWidget": ("coding_agent.tui.tools.calls", "GenerateImageWidget"),
    "PatchDiffWidget": ("coding_agent.tui.tools.calls", "PatchDiffWidget"),
    "ReadFileWidget": ("coding_agent.tui.tools.calls", "ReadFileWidget"),
    "ToolCallWidget": ("coding_agent.tui.tools.calls", "ToolCallWidget"),
    "diff_stats": ("coding_agent.tui.tools.calls", "diff_stats"),
    "make_tool_widget": ("coding_agent.tui.tools.calls", "make_tool_widget"),
    "make_unified_diff": ("coding_agent.tui.tools.calls", "make_unified_diff"),
    "ToolCallModal": ("coding_agent.tui.tools.modal", "ToolCallModal"),
    "IMAGE_MARKER_RE": ("coding_agent.tui.tools.images", "IMAGE_MARKER_RE"),
    "ImageAttachment": ("coding_agent.tui.tools.images", "ImageAttachment"),
    "ImageModal": ("coding_agent.tui.tools.images", "ImageModal"),
    "build_user_content": ("coding_agent.tui.tools.images", "build_user_content"),
    "display_from_content": ("coding_agent.tui.tools.images", "display_from_content"),
    "dropped_image_paths": ("coding_agent.tui.tools.images", "dropped_image_paths"),
    "image_summary": ("coding_agent.tui.tools.images", "image_summary"),
    "CompletedRunSummary": ("coding_agent.tui.tools.snapshots", "CompletedRunSummary"),
    "ToolCallSnapshot": ("coding_agent.tui.tools.snapshots", "ToolCallSnapshot"),
    "ToolCallSummary": ("coding_agent.tui.tools.snapshots", "ToolCallSummary"),
    "snapshot_from_call": ("coding_agent.tui.tools.snapshots", "snapshot_from_call"),
}

__all__ = [
    "BashToolHeader",
    "BashToolWidget",
    "CompletedRunSummary",
    "GenerateImageWidget",
    "IMAGE_MARKER_RE",
    "ImageAttachment",
    "ImageModal",
    "PatchDiffWidget",
    "ReadFileWidget",
    "ToolCallModal",
    "ToolCallSnapshot",
    "ToolCallSummary",
    "ToolCallWidget",
    "build_user_content",
    "diff_stats",
    "display_from_content",
    "dropped_image_paths",
    "image_summary",
    "make_tool_widget",
    "make_unified_diff",
    "snapshot_from_call",
]


def __getattr__(name: str) -> Any:
    return resolve(globals(), name, _EXPORTS)
