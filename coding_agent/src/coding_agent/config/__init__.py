"""Configuration, credentials, personalities, and prompts for coding_agent.

Exports load on first use. The path helpers in paths are plain stdlib; the
settings model (pydantic and core_harness.config) loads with the first
name that needs it.
"""

from __future__ import annotations

from coding_agent._lazy import resolve

# typing costs ~10 ms to import; type checkers treat a module-level
# TYPE_CHECKING = False the same as typing's.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any

    from coding_agent.config.paths import (
        DEFAULT_THEME,
        SPAWN_SETTINGS_NAME,
        THEME_FILE,
        saved_theme,
        spawn_settings_path,
        symphony_dir,
        user_theme_path,
    )
    from coding_agent.config.config import (
        ApprovalConfig,
        BashConfig,
        CodingAgentConfig,
        CompactionConfig,
        EvaluationConfig,
        LEARNING_MIN_OUTPUT_TOKENS,
        LangfuseConfig,
        LearningConfig,
        PluginsConfig,
        ReadFileConfig,
        SearchConfig,
        SkillSetting,
        SkillsConfig,
        SettingsSource,
        ToolsConfig,
        UpdatesConfig,
        WebSearchConfig,
        default_coding_agent_harness,
        ensure_spawn_settings,
        load_coding_agent_config,
        resolve_coding_agent_config,
    )

_EXPORTS = {
    "DEFAULT_THEME": ("coding_agent.config.paths", "DEFAULT_THEME"),
    "SPAWN_SETTINGS_NAME": ("coding_agent.config.paths", "SPAWN_SETTINGS_NAME"),
    "THEME_FILE": ("coding_agent.config.paths", "THEME_FILE"),
    "saved_theme": ("coding_agent.config.paths", "saved_theme"),
    "spawn_settings_path": ("coding_agent.config.paths", "spawn_settings_path"),
    "symphony_dir": ("coding_agent.config.paths", "symphony_dir"),
    "user_theme_path": ("coding_agent.config.paths", "user_theme_path"),
    "ApprovalConfig": ("coding_agent.config.config", "ApprovalConfig"),
    "BashConfig": ("coding_agent.config.config", "BashConfig"),
    "CodingAgentConfig": ("coding_agent.config.config", "CodingAgentConfig"),
    "CompactionConfig": ("coding_agent.config.config", "CompactionConfig"),
    "EvaluationConfig": ("coding_agent.config.config", "EvaluationConfig"),
    "LEARNING_MIN_OUTPUT_TOKENS": ("coding_agent.config.config", "LEARNING_MIN_OUTPUT_TOKENS"),
    "LangfuseConfig": ("coding_agent.config.config", "LangfuseConfig"),
    "LearningConfig": ("coding_agent.config.config", "LearningConfig"),
    "PluginsConfig": ("coding_agent.config.config", "PluginsConfig"),
    "ReadFileConfig": ("coding_agent.config.config", "ReadFileConfig"),
    "SearchConfig": ("coding_agent.config.config", "SearchConfig"),
    "SkillSetting": ("coding_agent.config.config", "SkillSetting"),
    "SkillsConfig": ("coding_agent.config.config", "SkillsConfig"),
    "SettingsSource": ("coding_agent.config.config", "SettingsSource"),
    "ToolsConfig": ("coding_agent.config.config", "ToolsConfig"),
    "UpdatesConfig": ("coding_agent.config.config", "UpdatesConfig"),
    "WebSearchConfig": ("coding_agent.config.config", "WebSearchConfig"),
    "default_coding_agent_harness": ("coding_agent.config.config", "default_coding_agent_harness"),
    "ensure_spawn_settings": ("coding_agent.config.config", "ensure_spawn_settings"),
    "load_coding_agent_config": ("coding_agent.config.config", "load_coding_agent_config"),
    "resolve_coding_agent_config": ("coding_agent.config.config", "resolve_coding_agent_config"),
}

__all__ = [
    "ApprovalConfig",
    "BashConfig",
    "CodingAgentConfig",
    "CompactionConfig",
    "DEFAULT_THEME",
    "EvaluationConfig",
    "LangfuseConfig",
    "LEARNING_MIN_OUTPUT_TOKENS",
    "LearningConfig",
    "PluginsConfig",
    "ReadFileConfig",
    "SPAWN_SETTINGS_NAME",
    "SearchConfig",
    "SkillSetting",
    "SkillsConfig",
    "SettingsSource",
    "THEME_FILE",
    "ToolsConfig",
    "UpdatesConfig",
    "WebSearchConfig",
    "default_coding_agent_harness",
    "ensure_spawn_settings",
    "load_coding_agent_config",
    "resolve_coding_agent_config",
    "saved_theme",
    "spawn_settings_path",
    "symphony_dir",
    "user_theme_path",
]


def __getattr__(name: str) -> Any:
    return resolve(globals(), name, _EXPORTS)
