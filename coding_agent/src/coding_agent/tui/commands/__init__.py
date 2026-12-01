"""Slash-command catalogs and handlers for the coding-agent TUI.

The catalog loads eagerly; ``CommandManager`` and its handler module (screens,
theme picker, agent reloads) load on first use.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from coding_agent._lazy import resolve
from coding_agent.commands.catalog import (
    EFFORT_CATALOG,
    EFFORTS,
    SLASH_COMMANDS,
    EffortOption,
    ModelOption,
    PersonalityOption,
    SlashCommand,
    command_matches,
    effort_matches,
    effort_options_for_model,
    find_model,
    find_personality,
    model_matches,
    model_options,
    model_supports_effort,
    personality_matches,
    personality_options,
)

if TYPE_CHECKING:
    from coding_agent.tui.commands.manager import CommandManager

_EXPORTS = {"CommandManager": ("coding_agent.tui.commands.manager", "CommandManager")}

__all__ = [
    "CommandManager",
    "EFFORT_CATALOG",
    "EFFORTS",
    "EffortOption",
    "model_options",
    "ModelOption",
    "PersonalityOption",
    "SLASH_COMMANDS",
    "SlashCommand",
    "command_matches",
    "effort_matches",
    "effort_options_for_model",
    "find_model",
    "find_personality",
    "model_matches",
    "model_supports_effort",
    "personality_matches",
    "personality_options",
]


def __getattr__(name: str) -> Any:
    return resolve(globals(), name, _EXPORTS)
