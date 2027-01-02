"""Product configuration loaded from a spawn-time settings file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final, Literal, Self, Union

from core_ai.types import ModelSettings
from core_harness.mcp_client.config import McpConfig, McpServerConfig
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from coding_agent.config.paths import (
    DEFAULT_THEME,
    SPAWN_SETTINGS_NAME,
    THEME_FILE,
    spawn_settings_path,
    user_theme_path,
)
from coding_agent.config.prompts import SUBAGENT_SYSTEM_PROMPT
from coding_agent.permissions.rules import PolicyRule, parse_rule_string
from core_harness import HarnessConfig

SettingsSource = Union["CodingAgentConfig", str, Path]


class ApprovalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["ask", "always_allow"] = "ask"
    allow_answers: set[str] = Field(
        default_factory=lambda: {"y", "yes", "allow", "allow once", "a"}
    )
    broad_patch_chars: int = Field(default=400, ge=1)
    require_for_bash: bool = True
    require_for_overwrite: bool = True
    require_for_broad_patch: bool = True
    require_for_web_search: bool = True
    require_for_mcp: bool = True
    require_for_browser: bool = True
    allow: list[str] = Field(default_factory=list)
    ask: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)
    rules: list[PolicyRule] = Field(default_factory=list)
    use_default_rules: bool = True
    allow_test_runners: bool = False

    @model_validator(mode="after")
    def _rule_strings_are_valid(self) -> Self:
        for pattern in (*self.allow, *self.ask, *self.deny):
            parse_rule_string(pattern, "ask")
        return self


class BashConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_timeout_seconds: int = Field(default=30, ge=1)
    max_timeout_seconds: int = Field(default=120, ge=1)
    max_output_bytes: int = Field(default=32000, ge=1)
    max_background_seconds: int = Field(default=3600, ge=1)


class ReadFileConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_text_bytes: int = Field(default=32000, ge=1)
    max_image_bytes: int = Field(default=8000000, ge=1)


class SearchConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_max_results: int = Field(default=100, ge=1)
    default_max_line_chars: int = Field(default=240, ge=1)
    binary_sniff_bytes: int = Field(default=8192, ge=1)


class WebSearchConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    default_max_results: int = Field(default=5, ge=1, le=10)
    timeout_seconds: int = Field(default=20, ge=1)
    max_output_chars: int = Field(default=12000, ge=1)


class ToolsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    codemode: bool = True
    bash: BashConfig = Field(default_factory=BashConfig)
    read_file: ReadFileConfig = Field(default_factory=ReadFileConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    web_search: WebSearchConfig = Field(default_factory=WebSearchConfig)


LEARNING_MIN_OUTPUT_TOKENS: Final[int] = 8192


class LearningConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    max_output_tokens: int = Field(default=LEARNING_MIN_OUTPUT_TOKENS, ge=1)
    max_lessons: int = Field(default=200, ge=1)
    context_limit: int = Field(default=6, ge=1)
    context_max_chars: int = Field(default=1400, ge=1)

    @field_validator("max_output_tokens")
    @classmethod
    def at_least_floor(cls, value: int) -> int:
        return max(value, LEARNING_MIN_OUTPUT_TOKENS)


SKILLS_CATALOG_TOKENS: Final = 6000


SkillSetting = Literal["on", "name-only", "manual"]


class SkillsConfig(BaseModel):

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    max_skills: int = Field(default=100, ge=1)
    max_context_tokens: int = Field(default=SKILLS_CATALOG_TOKENS, ge=1)
    roots: list[Path] = Field(default_factory=list)
    settings: dict[str, SkillSetting] = Field(default_factory=dict)
    disabled: list[str] = Field(default_factory=list)


class PluginsConfig(BaseModel):

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    entries: list[Any] = Field(default_factory=list)
    authorized_roots: list[Any] = Field(default_factory=list)


def default_coding_agent_harness() -> HarnessConfig:
    return HarnessConfig(
        max_turns=None,
        max_tool_calls=None,
        max_runtime_seconds=None,
        spawn_max_turns=None,
        tool_result_max_chars=32_000,
        context_warn_threshold=32_000,
        context_compact_ratio=0.8,
        context_target_tokens=40_000,
        compaction_keep_recent_tools=32,
        subagent_system_prompt=SUBAGENT_SYSTEM_PROMPT,
    )


class UpdatesConfig(BaseModel):

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    auto: bool = False


class NotificationsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sound: Literal["off", "bell", "osc9"] = "bell"
    on_turn_end: bool = True
    on_approval: bool = True


class CodingAgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    harness: HarnessConfig = Field(default_factory=default_coding_agent_harness)
    approvals: ApprovalConfig = Field(default_factory=ApprovalConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    learning: LearningConfig = Field(default_factory=LearningConfig)
    recap_enabled: bool = True
    title_enabled: bool = True
    title_model: str | None = None
    notifications: NotificationsConfig = Field(default_factory=NotificationsConfig)
    skills: SkillsConfig = Field(default_factory=SkillsConfig)
    plugins: PluginsConfig = Field(default_factory=PluginsConfig)
    updates: UpdatesConfig = Field(default_factory=UpdatesConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
    model_settings: ModelSettings | None = None
    last_model: str | None = None
    last_effort: str | None = None
    personality: str | None = "direct"
    theme: str = DEFAULT_THEME
    unattended: bool = Field(default=False, exclude=True)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"Unable to read config file {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in config file {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"Config file {path} must contain a JSON object")
    return payload


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _normalize_legacy_config(payload: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(payload)

    harness = normalized.get("harness")
    if isinstance(harness, dict) and "spawn_context_tokens" in harness:
        harness = dict(harness)
        harness.pop("spawn_context_tokens")
        normalized["harness"] = harness

    bash = normalized.get("tools", {})
    if isinstance(bash, dict):
        bash = bash.get("bash")
        if isinstance(bash, dict):
            bash = dict(bash)
            for key in ("default_timeout_seconds", "max_timeout_seconds"):
                if bash.get(key) is None:
                    bash.pop(key, None)
            tools = dict(normalized["tools"])
            tools["bash"] = bash
            normalized["tools"] = tools

    learning = normalized.get("learning")
    if isinstance(learning, dict) and learning.get("enabled") is False and set(learning) <= {"enabled"}:
        learning = dict(learning)
        learning.pop("enabled")
        normalized["learning"] = learning

    return normalized


def _validate_tools(config: CodingAgentConfig) -> None:
    if config.tools.bash.default_timeout_seconds > config.tools.bash.max_timeout_seconds:
        raise ValueError(
            "tools.bash.default_timeout_seconds cannot exceed max_timeout_seconds"
        )


def load_coding_agent_config(
    workspace: str | Path | None = None,
    *,
    path: str | Path | None = None,
) -> CodingAgentConfig:
    if path is not None:
        source = Path(path).expanduser().resolve()
    elif workspace is not None:
        source = spawn_settings_path(workspace)
    else:
        raise ValueError("path or workspace is required")
    if not source.exists():
        raise ValueError(f"Config file does not exist: {source}")
    payload = _normalize_legacy_config(_read_json(source))
    payload = _merge(CodingAgentConfig().model_dump(mode="json"), payload)
    config = CodingAgentConfig.model_validate(payload, extra="ignore")
    _validate_tools(config)
    return config


def resolve_coding_agent_config(source: SettingsSource) -> CodingAgentConfig:
    if isinstance(source, CodingAgentConfig):
        return source
    return load_coding_agent_config(path=source)


def ensure_spawn_settings(
    workspace: str | Path,
    *,
    config: CodingAgentConfig | None = None,
    overrides: dict[str, Any] | None = None,
) -> CodingAgentConfig:
    workspace = Path(workspace).expanduser().resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    path = spawn_settings_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)

    if config is not None:
        payload = config.model_dump(mode="json")
    elif path.exists():
        payload = _normalize_legacy_config(_read_json(path))
        payload = _merge(CodingAgentConfig().model_dump(mode="json"), payload)
        payload = CodingAgentConfig.model_validate(payload, extra="ignore").model_dump(mode="json")
    else:
        payload = CodingAgentConfig().model_dump(mode="json")

    if overrides:
        payload = _merge(payload, overrides)

    resolved = CodingAgentConfig.model_validate(payload)
    resolved.unattended = resolved.unattended or bool(config and config.unattended)
    _validate_tools(resolved)
    path.write_text(
        json.dumps(resolved.model_dump(mode="json"), indent=2) + "\n",
        encoding="utf-8",
    )
    return resolved


__all__ = [
    "DEFAULT_THEME",
    "ApprovalConfig",
    "BashConfig",
    "CodingAgentConfig",
    "LEARNING_MIN_OUTPUT_TOKENS",
    "LearningConfig",
    "McpConfig",
    "McpServerConfig",
    "PluginsConfig",
    "ReadFileConfig",
    "SPAWN_SETTINGS_NAME",
    "THEME_FILE",
    "SearchConfig",
    "SettingsSource",
    "SkillSetting",
    "SkillsConfig",
    "ToolsConfig",
    "UpdatesConfig",
    "WebSearchConfig",
    "ensure_spawn_settings",
    "load_coding_agent_config",
    "resolve_coding_agent_config",
    "spawn_settings_path",
    "user_theme_path",
]
