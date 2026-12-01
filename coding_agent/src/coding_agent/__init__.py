"""Symphony coding agent: workspace tools, JSONL sessions and the Textual TUI.

Every export loads on first use, so ``import coding_agent`` (and the
``symphony`` entry point that lives under it) costs no agent, tool or provider
imports.
"""

from __future__ import annotations

from coding_agent._lazy import resolve

# typing costs ~10 ms to import; the entry point runs through this module.
# Type checkers treat a module-level TYPE_CHECKING = False the same as typing's.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any

    from coding_agent.agent import CodingAgent, build_agent
    from coding_agent.addons.learning import LearningAddon, LearningLoop, LearningReview, LearningStore, Lesson
    from coding_agent.addons.persistence import JsonlPersistence, SessionSummary
    from coding_agent.config.prompts import SUBAGENT_SYSTEM_PROMPT, SYSTEM_PROMPT
    from coding_agent.tools import (
        AskUserArgs, AskUserTool, BashArgs, BashTool,
        GenerateImageArgs, GenerateImageTool, PatchArgs, PatchTool, ReadFileArgs, ReadFileTool,
        SearchArgs, SearchTool, TOOL_CLASSES, ToolArgsModel, WebSearchArgs, WebSearchTool, WorkspaceTool,
        WriteFileArgs, WriteFileTool, build_tools,
    )

_TOOL_NAMES = (
    "AskUserArgs", "AskUserTool", "BashArgs", "BashTool",
    "GenerateImageArgs", "GenerateImageTool", "PatchArgs", "PatchTool", "ReadFileArgs", "ReadFileTool",
    "SearchArgs", "SearchTool", "TOOL_CLASSES", "ToolArgsModel", "WebSearchArgs", "WebSearchTool", "WorkspaceTool",
    "WriteFileArgs", "WriteFileTool", "build_tools",
)
_EXPORTS: dict[str, tuple[str, str]] = {
    "CodingAgent": ("coding_agent.agent", "CodingAgent"),
    "build_agent": ("coding_agent.agent", "build_agent"),
    **{
        name: ("coding_agent.addons.learning", name)
        for name in ("LearningAddon", "LearningLoop", "LearningReview", "LearningStore", "Lesson")
    },
    "JsonlPersistence": ("coding_agent.addons.persistence", "JsonlPersistence"),
    "SessionSummary": ("coding_agent.addons.persistence", "SessionSummary"),
    "SUBAGENT_SYSTEM_PROMPT": ("coding_agent.config.prompts", "SUBAGENT_SYSTEM_PROMPT"),
    "SYSTEM_PROMPT": ("coding_agent.config.prompts", "SYSTEM_PROMPT"),
    **{name: ("coding_agent.tools", name) for name in _TOOL_NAMES},
}

__all__ = [
    "AskUserArgs", "AskUserTool", "BashArgs", "BashTool", "CodingAgent",
    "GenerateImageArgs", "GenerateImageTool", "LearningAddon", "LearningLoop", "LearningReview",
    "LearningStore", "Lesson", "PatchArgs", "PatchTool", "ReadFileArgs",
    "ReadFileTool", "SUBAGENT_SYSTEM_PROMPT", "SYSTEM_PROMPT", "SearchArgs", "SearchTool",
    "JsonlPersistence", "SessionSummary", "TOOL_CLASSES", "ToolArgsModel", "WebSearchArgs", "WebSearchTool",
    "WorkspaceTool",
    "WriteFileArgs", "WriteFileTool", "build_agent", "build_tools",
]


def __getattr__(name: str) -> Any:
    return resolve(globals(), name, _EXPORTS)
