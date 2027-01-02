"""Symphony coding agent: workspace tools, JSONL sessions and the Textual TUI.

Exports load on first use, so ``import coding_agent`` (and the ``symphony``
entry point under it) imports no agent, tool or provider code.
"""

from importlib import import_module

_EXPORTS = {
    "AgentModule": "coding_agent.runtime.modules",
    "Workflow": "coding_agent.runtime.workflow", "WorkflowPaused": "coding_agent.runtime.workflow",
    "StepInterrupted": "coding_agent.runtime.workflow",
    "CodingAgent": "coding_agent.agent", "build_agent": "coding_agent.agent",
    "LearningAddon": "coding_agent.addons.learning.addon",
    "LearningLoop": "coding_agent.addons.learning.loop", "LearningReview": "coding_agent.addons.learning.loop",
    "LearningStore": "coding_agent.addons.learning.store", "Lesson": "coding_agent.addons.learning.store",
    "JsonlPersistence": "coding_agent.addons.persistence.jsonl",
    "LocalSessionStore": "coding_agent.addons.persistence.protocol",
    "SessionSummary": "coding_agent.addons.persistence.jsonl",
    "SUBAGENT_SYSTEM_PROMPT": "coding_agent.config.prompts", "SYSTEM_PROMPT": "coding_agent.config.prompts",
    "AskUserArgs": "coding_agent.tools.ask_user", "AskUserTool": "coding_agent.tools.ask_user",
    "BashArgs": "coding_agent.tools.bash", "BashTool": "coding_agent.tools.bash",
    "PatchArgs": "coding_agent.tools.patch", "PatchTool": "coding_agent.tools.patch",
    "ReadFileArgs": "coding_agent.tools.read_file", "ReadFileTool": "coding_agent.tools.read_file",
    "SearchArgs": "coding_agent.tools.search", "SearchTool": "coding_agent.tools.search",
    "WebSearchArgs": "coding_agent.tools.web_search", "WebSearchTool": "coding_agent.tools.web_search",
    "WriteFileArgs": "coding_agent.tools.write_file", "WriteFileTool": "coding_agent.tools.write_file",
    "ToolArgsModel": "coding_agent.tools.base", "WorkspaceTool": "coding_agent.tools.base",
    "TOOL_CLASSES": "coding_agent.tools.toolset", "build_tools": "coding_agent.tools.toolset",
}
__all__ = sorted(_EXPORTS)


def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(f"module 'coding_agent' has no attribute {name!r}")
    value = globals()[name] = import_module(_EXPORTS[name]).__dict__[name]
    return value
