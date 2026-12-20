"""The workspace tools an agent gets, built from the tools config."""

from __future__ import annotations

from pathlib import Path
from typing import List, Type

from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.config.config import ToolsConfig
from coding_agent.tools.ask_user import AskUserTool
from coding_agent.tools.base import WorkspaceTool
from coding_agent.tools.bash import BashTool
from coding_agent.tools.bash_jobs import BashJobs
from coding_agent.tools.codemode import CodeModeTool
from coding_agent.tools.create_artifact import CreateArtifactTool
from coding_agent.tools.delete_artifact import DeleteArtifactTool
from coding_agent.tools.mcp_tool import McpTool
from coding_agent.tools.memory import MemoryGetTool, MemorySearchTool, MemoryTool
from coding_agent.tools.patch import PatchTool
from coding_agent.tools.read_file import ReadFileTool
from coding_agent.tools.read_thread import ReadThreadTool
from coding_agent.tools.search import SearchTool
from coding_agent.tools.update_artifact import UpdateArtifactTool
from coding_agent.tools.web_search import WebSearchTool
from coding_agent.tools.write_file import WriteFileTool
from core_harness import Tool

TOOL_CLASSES: tuple[Type[WorkspaceTool], ...] = (
    ReadFileTool,
    WriteFileTool,
    CreateArtifactTool,
    UpdateArtifactTool,
    DeleteArtifactTool,
    MemoryTool,
    MemorySearchTool,
    MemoryGetTool,
    PatchTool,
    BashTool,
    SearchTool,
    WebSearchTool,
    AskUserTool,
    ReadThreadTool,
    McpTool,
)


def build_tools(
    workspace: str | Path,
    *,
    config: ToolsConfig | None = None,
    learning_enabled: bool = False,
    unattended: bool = False,
    bash_jobs: BashJobs | None = None,
    learning_store: object | None = None,
    mcp_manager: object | None = None,
    thread_store: JsonlPersistence | None = None,
) -> List[Tool]:
    tools_config = config or ToolsConfig()
    configured = {
        AskUserTool: {"unattended": unattended},
        BashTool: {"config": tools_config.bash, "jobs": bash_jobs},
        ReadFileTool: {"config": tools_config.read_file},
        SearchTool: {"config": tools_config.search},
        WebSearchTool: {"config": tools_config.web_search},
        MemoryTool: {"store": learning_store},
        MemorySearchTool: {"store": learning_store},
        MemoryGetTool: {"store": learning_store},
        ReadThreadTool: {"store": thread_store},
        McpTool: {"manager": mcp_manager},
    }
    skipped: set[Type[WorkspaceTool]] = set()
    if not learning_enabled:
        skipped |= {MemoryTool, MemorySearchTool, MemoryGetTool}
    if not tools_config.web_search.enabled:
        skipped.add(WebSearchTool)
    if thread_store is None:
        skipped.add(ReadThreadTool)
    # The gateway exists only when there is a server to reach.
    if mcp_manager is None or not getattr(mcp_manager, "enabled", False):
        skipped.add(McpTool)
    classes = tuple(tool for tool in TOOL_CLASSES if tool not in skipped)
    tools = [
        tool_class(workspace, **configured.get(tool_class, {})).as_harness_tool()
        for tool_class in classes
    ]
    if tools_config.codemode:
        tools.append(CodeModeTool(workspace, tools))
    return tools
