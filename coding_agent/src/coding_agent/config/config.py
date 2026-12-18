"""Product configuration loaded from a spawn-time settings file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator

from coding_agent.config.paths import (
    DEFAULT_THEME,
    SPAWN_SETTINGS_NAME,
    THEME_FILE,
    spawn_settings_path,
    user_theme_path,
)
from coding_agent.config.prompts import SUBAGENT_SYSTEM_PROMPT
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
    # Ask before each ``mcp`` call (listing and describing tools never asks).
    require_for_mcp: bool = True
    # fnmatch patterns on the bash command, on the path for write_file /
    # patch / generate_image, on ``web_search:<query>`` for a web search, or
    # on ``mcp:<server>/<tool>`` for an MCP tool call.
    # deny wins over every mode, including unattended.
    allow: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)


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

    # False removes the tool, so no query can leave the machine through it.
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


MCP_SERVER_NAME = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"
McpTransport = Literal["stdio", "sse", "http"]
_TRANSPORT_ALIASES = {"streamable-http": "http", "streamable_http": "http", "streamableHttp": "http"}


class McpServerConfig(BaseModel):
    """One MCP server, in the shape Claude Code's ``.mcp.json`` uses.

    ``command`` (with ``args``, ``env``, ``cwd``) starts a stdio server; ``url``
    reaches a remote one over ``http`` (streamable HTTP, the default for a URL)
    or legacy ``sse``. ``${VAR}`` in ``env``, ``headers`` and ``url`` expands
    from the environment when the server connects.
    """

    model_config = ConfigDict(extra="forbid")

    type: McpTransport | None = None
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    # Remote servers only: answer a 401 with the MCP OAuth flow (discovery,
    # dynamic registration, PKCE). Tokens are stored under ~/.symphony/mcp/auth.
    oauth: bool = True
    oauth_scope: str | None = None
    enabled: bool = True
    # Only these tool names are offered; None offers every tool the server lists.
    tools: list[str] | None = None
    connect_timeout_seconds: int = Field(default=30, ge=1)
    timeout_seconds: int = Field(default=120, ge=1)

    @field_validator("type", mode="before")
    @classmethod
    def _transport_alias(cls, value: Any) -> Any:
        return _TRANSPORT_ALIASES.get(value, value) if isinstance(value, str) else value

    @property
    def transport(self) -> McpTransport:
        if self.type is not None:
            return self.type
        return "stdio" if self.command else "http"

    def check(self) -> None:
        if self.transport == "stdio" and not (self.command or "").strip():
            raise ValueError("a stdio MCP server needs a command")
        if self.transport in {"sse", "http"} and not (self.url or "").strip():
            raise ValueError(f"an {self.transport} MCP server needs a url")


class McpConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # False removes the mcp tool and starts no server.
    enabled: bool = True
    servers: dict[str, McpServerConfig] = Field(default_factory=dict)
    max_output_chars: int = Field(default=20000, ge=1)
    # Local port the OAuth redirect lands on; registered with each server's
    # authorization server, so changing it means signing in again.
    oauth_callback_port: int = Field(default=33418, ge=1, le=65535)

    @field_validator("servers")
    @classmethod
    def _valid_servers(cls, servers: dict[str, McpServerConfig]) -> dict[str, McpServerConfig]:
        import re

        for name, server in servers.items():
            if not re.match(MCP_SERVER_NAME, name):
                raise ValueError(
                    f"MCP server name {name!r} must be letters, digits, '-' or '_' (max 64)"
                )
            try:
                server.check()
            except ValueError as exc:
                raise ValueError(f"mcp.servers.{name}: {exc}") from None
        return servers


# Reasoning models spend hidden reasoning tokens from the same output budget
# as the extraction JSON. Below this, a reasoning model can return no text.
LEARNING_MIN_OUTPUT_TOKENS: Final[int] = 8192


REPOSITORY = r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+$"
PACKAGE_HOSTS: Final = (
    "github.com",
    "codeload.github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "pypi.org",
    "files.pythonhosted.org",
    "registry.npmjs.org",
)


class SandboxConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template: str = "symphony-sandbox"
    allowed_repos: list[Annotated[str, Field(pattern=REPOSITORY)]] = Field(default_factory=list)
    allowed_hosts: list[str] = Field(default_factory=lambda: list(PACKAGE_HOSTS))
    idle_seconds: int = Field(default=900, ge=120, le=3600)
    github_server: str = Field(default="github", pattern=MCP_SERVER_NAME)


class LearningConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # On for new installs. A stored ``false`` with no other learning keys is the
    # value ``ensure_spawn_settings`` used to write, not a user choice; that case
    # is turned back on in ``_normalize_legacy_config``. ``--no-learning`` still
    # disables it for the process and rewrites the file.
    enabled: bool = True
    max_output_tokens: int = Field(default=LEARNING_MIN_OUTPUT_TOKENS, ge=1)
    max_lessons: int = Field(default=200, ge=1)
    # Retained for existing config files; memory is retrieved through tools now.
    context_limit: int = Field(default=6, ge=1)
    context_max_chars: int = Field(default=1400, ge=1)

    @field_validator("max_output_tokens")
    @classmethod
    def at_least_floor(cls, value: int) -> int:
        """Raise smaller caps to the floor.

        ``ensure_spawn_settings`` wrote the old default (900) into every
        ``~/.symphony/config.json``, so a stored 900 cannot be told apart from a
        deliberate choice, and any cap this small starves reasoning models.
        The resolved value is written back, so old files migrate on launch.
        """
        return max(value, LEARNING_MIN_OUTPUT_TOKENS)


SKILLS_CATALOG_TOKENS: Final = 6000


SkillSetting = Literal["on", "name-only", "manual"]


class SkillsConfig(BaseModel):
    """Which skills the prompt lists, and how much prompt they may cost.

    ``max_context_tokens`` bounds the whole catalog block (header and every line).
    ``settings`` sets one skill's catalog mode: ``on`` (name, description, path),
    ``name-only``, or ``manual`` (never listed; point the model at its SKILL.md yourself). A skill without a
    setting is ``manual`` if its front matter says ``invocation: manual``, else ``on``.
    ``disabled`` skills are not loaded at all. ``symphony skills`` edits both.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    max_skills: int = Field(default=100, ge=1)
    max_context_tokens: int = Field(default=SKILLS_CATALOG_TOKENS, ge=1)
    roots: list[Path] = Field(default_factory=list)
    settings: dict[str, SkillSetting] = Field(default_factory=dict)
    disabled: list[str] = Field(default_factory=list)


class PluginsConfig(BaseModel):
    """Plugins are installed with ``symphony plugins`` and recorded in ``<symphony home>/plugins/state.json``.

    ``enabled`` is the master switch. Trust for plugin code is never set here.
    ``entries`` and ``authorized_roots`` are what 0.0.5 wrote. Nothing reads them;
    they remain so a config file from that release still loads.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    entries: list[Any] = Field(default_factory=list)
    authorized_roots: list[Any] = Field(default_factory=list)


class CompactionConfig(BaseModel):
    """Bounds for the model-written compaction summary. Keep/drop limits live on ``harness``."""

    model_config = ConfigDict(extra="forbid")

    max_output_tokens: int = Field(default=700, ge=1)
    max_transcript_chars: int = Field(default=24_000, ge=1)


def default_coding_agent_harness() -> HarnessConfig:
    """Product harness settings. Engine field defaults fill the rest."""
    return HarnessConfig(
        max_turns=None,
        max_tool_calls=None,
        max_runtime_seconds=None,
        spawn_max_turns=None,
        tool_result_max_chars=32_000,
        context_warn_threshold=32_000,
        context_compact_ratio=0.8,
        context_target_tokens=80_000,
        compaction_keep_recent_tools=32,
        subagent_system_prompt=SUBAGENT_SYSTEM_PROMPT,
    )


class UpdatesConfig(BaseModel):
    """Pre-start comparison of the installed coding agent with its PyPI release."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    # False asks before replacing the installed package. True installs the
    # newer published release without a prompt.
    auto: bool = False


class CodingAgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    harness: HarnessConfig = Field(default_factory=default_coding_agent_harness)
    approvals: ApprovalConfig = Field(default_factory=ApprovalConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    learning: LearningConfig = Field(default_factory=LearningConfig)
    compaction: CompactionConfig = Field(default_factory=CompactionConfig)
    # Interactive, display-only turn recap; independent of memory capture.
    recap_enabled: bool = True
    skills: SkillsConfig = Field(default_factory=SkillsConfig)
    plugins: PluginsConfig = Field(default_factory=PluginsConfig)
    updates: UpdatesConfig = Field(default_factory=UpdatesConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    last_model: str | None = None
    # Default "direct" inserts that catalog segment. null = stock prompt only.
    personality: str | None = "direct"
    # "default" is Symphony's own dark palette; otherwise "<plugin>:<Theme Name>"
    # from an enabled plugin. A ~/.symphony/theme.toml still overrides it.
    theme: str = DEFAULT_THEME
    # Runtime-only (--unattended): never written back to config.json.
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
    """Translate settings written by older coding-agent versions."""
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

    # Older builds persisted learning.enabled=false as the product default, so a
    # file that only says that cannot be told apart from a deliberate opt-out.
    # Drop the flag and let the field default (true) apply. Any other learning
    # key means the user edited this block; leave their enabled value alone.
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
    """Load a spawn settings file. Omitted keys use ``CodingAgentConfig`` field defaults."""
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
    """Create or refresh ``~/.symphony/config.json`` and return it.

    An existing global file is the starting point. Missing keys are filled from
    ``CodingAgentConfig`` field defaults, then the complete resolved settings
    are written back so the user-wide file is the source of truth.
    """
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
    "CompactionConfig",
    "LEARNING_MIN_OUTPUT_TOKENS",
    "LearningConfig",
    "McpConfig",
    "McpServerConfig",
    "PluginsConfig",
    "ReadFileConfig",
    "SPAWN_SETTINGS_NAME",
    "SandboxConfig",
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
