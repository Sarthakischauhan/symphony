"""Coding-agent tools.

Exports load on first use, so a light helper module here (ignore) does
not load every tool with pydantic and core_harness.
"""

from __future__ import annotations

from coding_agent._lazy import resolve

# typing costs ~10 ms to import; type checkers treat a module-level
# TYPE_CHECKING = False the same as typing's.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any

    from coding_agent.tools.base import ToolArgsModel, WorkspaceTool
    from coding_agent.tools.ask_user import AskUserArgs, AskUserTool
    from coding_agent.tools.bash import BashArgs, BashTool
    from coding_agent.tools.bash_jobs import BashJobs
    from coding_agent.tools.generate_image import GenerateImageArgs, GenerateImageTool
    from coding_agent.tools.memory import MemoryArgs, MemoryGetTool, MemorySearchTool, MemoryTool
    from coding_agent.tools.patch import PatchArgs, PatchTool
    from coding_agent.tools.read_file import ReadFileArgs, ReadFileTool
    from coding_agent.tools.save_artifact import SaveArtifactArgs, SaveArtifactTool
    from coding_agent.tools.search import SearchArgs, SearchTool
    from coding_agent.tools.web_search import WebSearchArgs, WebSearchTool
    from coding_agent.tools.write_file import WriteFileArgs, WriteFileTool
    from coding_agent.tools.toolset import TOOL_CLASSES, build_tools

_EXPORTS = {
    "ToolArgsModel": ("coding_agent.tools.base", "ToolArgsModel"),
    "WorkspaceTool": ("coding_agent.tools.base", "WorkspaceTool"),
    "AskUserArgs": ("coding_agent.tools.ask_user", "AskUserArgs"),
    "AskUserTool": ("coding_agent.tools.ask_user", "AskUserTool"),
    "BashArgs": ("coding_agent.tools.bash", "BashArgs"),
    "BashTool": ("coding_agent.tools.bash", "BashTool"),
    "BashJobs": ("coding_agent.tools.bash_jobs", "BashJobs"),
    "GenerateImageArgs": ("coding_agent.tools.generate_image", "GenerateImageArgs"),
    "GenerateImageTool": ("coding_agent.tools.generate_image", "GenerateImageTool"),
    "MemoryArgs": ("coding_agent.tools.memory", "MemoryArgs"),
    "MemoryGetTool": ("coding_agent.tools.memory", "MemoryGetTool"),
    "MemorySearchTool": ("coding_agent.tools.memory", "MemorySearchTool"),
    "MemoryTool": ("coding_agent.tools.memory", "MemoryTool"),
    "PatchArgs": ("coding_agent.tools.patch", "PatchArgs"),
    "PatchTool": ("coding_agent.tools.patch", "PatchTool"),
    "ReadFileArgs": ("coding_agent.tools.read_file", "ReadFileArgs"),
    "ReadFileTool": ("coding_agent.tools.read_file", "ReadFileTool"),
    "SaveArtifactArgs": ("coding_agent.tools.save_artifact", "SaveArtifactArgs"),
    "SaveArtifactTool": ("coding_agent.tools.save_artifact", "SaveArtifactTool"),
    "SearchArgs": ("coding_agent.tools.search", "SearchArgs"),
    "SearchTool": ("coding_agent.tools.search", "SearchTool"),
    "WebSearchArgs": ("coding_agent.tools.web_search", "WebSearchArgs"),
    "WebSearchTool": ("coding_agent.tools.web_search", "WebSearchTool"),
    "WriteFileArgs": ("coding_agent.tools.write_file", "WriteFileArgs"),
    "WriteFileTool": ("coding_agent.tools.write_file", "WriteFileTool"),
    "TOOL_CLASSES": ("coding_agent.tools.toolset", "TOOL_CLASSES"),
    "build_tools": ("coding_agent.tools.toolset", "build_tools"),
}

__all__ = [
    "AskUserArgs", "AskUserTool", "BashArgs", "BashJobs", "BashTool",
    "GenerateImageArgs", "GenerateImageTool", "MemoryArgs", "MemoryGetTool", "MemorySearchTool", "MemoryTool", "PatchArgs", "PatchTool",
    "ReadFileArgs", "ReadFileTool", "SaveArtifactArgs", "SaveArtifactTool", "SearchArgs", "SearchTool", "TOOL_CLASSES",
    "ToolArgsModel", "WebSearchArgs", "WebSearchTool", "WorkspaceTool", "WriteFileArgs", "WriteFileTool",
    "build_tools",
]


def __getattr__(name: str) -> Any:
    return resolve(globals(), name, _EXPORTS)
