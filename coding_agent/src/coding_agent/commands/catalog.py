"""Slash-command catalogs and option matching."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

from coding_agent.config.personalities import load_personalities
from core_ai import ModelInfo, get_model, list_models


@dataclass(frozen=True)
class SlashCommand:
    name: str
    description: str
    argument: str = ""

    @property
    def usage(self) -> str:
        return f"/{self.name}{f' {self.argument}' if self.argument else ''}"


@dataclass(frozen=True)
class ModelOption:
    id: str
    label: str
    description: str


@dataclass(frozen=True)
class EffortOption:
    id: str
    label: str
    description: str


@dataclass(frozen=True)
class PersonalityOption:
    id: str
    label: str
    description: str


def model_options(providers: Iterable[str] | None = None) -> tuple[ModelOption, ...]:
    """Build TUI choices from the core_ai catalog, optionally by provider."""
    source = list_models() if providers is None else tuple(
        model for provider in providers for model in list_models(provider)
    )
    return tuple(
        ModelOption(
            id=model.full_id,
            label=model.id,
            description=f"{model.provider} · {model.api.replace('_', ' ')}",
        )
        for model in source
    )


def find_model(
    value: str,
    models: Iterable[ModelOption] | None = None,
) -> Optional[ModelOption]:
    models = model_options() if models is None else models
    needle = value.strip().lower()
    if not needle:
        return None
    matches = [
        model for model in models
        if needle in {model.id.lower(), model.id.split(":", 1)[-1].lower(), model.label.lower()}
    ]
    return matches[0] if len(matches) == 1 else None


def model_matches(
    value: str,
    models: Iterable[ModelOption] | None = None,
) -> tuple[ModelOption, ...]:
    models = model_options() if models is None else models
    needle = value.strip().lower()
    return tuple(model for model in models if not needle or needle in model.id.lower() or needle in model.label.lower())


DEFAULT_EFFORT = "default"
EFFORT_CATALOG = (
    EffortOption(DEFAULT_EFFORT, "Default", "Use the model's own default"),
    EffortOption("none", "None", "Fastest · no deliberate reasoning"),
    EffortOption("minimal", "Minimal", "Very fast · barely any reasoning"),
    EffortOption("low", "Low", "Fast · lightweight reasoning"),
    EffortOption("medium", "Medium", "Balanced speed and depth"),
    EffortOption("high", "High", "Deeper reasoning"),
    EffortOption("xhigh", "Extra high", "Extended reasoning"),
    EffortOption("max", "Maximum", "Deepest reasoning · slowest"),
)
EFFORTS = tuple(option.id for option in EFFORT_CATALOG)


def effort_matches(
    value: str,
    efforts: Iterable[EffortOption] = EFFORT_CATALOG,
) -> tuple[EffortOption, ...]:
    needle = value.strip().lower()
    return tuple(
        effort
        for effort in efforts
        if not needle
        or needle in effort.id.lower()
        or needle in effort.label.lower()
    )


def effort_options_for_model(model_id: str) -> tuple[EffortOption, ...]:
    """Return only effort levels advertised by the active model."""
    model = model_info(model_id)
    if model is None or not model.thinking_level_map:
        return ()

    supported = {
        "none" if level == "off" else level
        for level, provider_value in model.thinking_level_map
        if provider_value is not None
    }
    return tuple(
        option
        for option in EFFORT_CATALOG
        if option.id == DEFAULT_EFFORT or option.id in supported
    )


def model_info(model_id: str) -> Optional[ModelInfo]:
    provider, separator, model_name = model_id.partition(":")
    if not separator:
        return None
    return get_model(provider, model_name)


def model_supports_effort(model_id: str) -> bool:
    return bool(effort_options_for_model(model_id))


def supported_effort(model_id: str, effort: str | None) -> str | None:
    if effort not in EFFORTS or effort == DEFAULT_EFFORT:
        return None
    if model_info(model_id) is None:
        return effort
    return effort if effort in {option.id for option in effort_options_for_model(model_id)} else None


def effort_label(model_id: str, effort: str | None) -> str:
    if not model_supports_effort(model_id):
        return ""
    return supported_effort(model_id, effort) or DEFAULT_EFFORT


SLASH_COMMANDS = (
    SlashCommand("model", "View or switch the active model", "[model]"),
    SlashCommand("personality", "View or switch the agent personality", "[id]"),
    SlashCommand("theme", "Preview and switch the color theme", "[name]"),
    SlashCommand("effort", "Set model reasoning effort", "[level]"),
    SlashCommand("login", "Sign in or add a model provider", "[name]"),
    SlashCommand("perf", "View latest run latency and prompt-cache usage"),
    SlashCommand("stats", "View yearly token usage, activity heatmap, and streaks", "[year]"),
    SlashCommand("usage", "View provider subscription usage"),
    SlashCommand("new", "Start a fresh conversation"),
    SlashCommand("fork", "Copy this conversation through its latest completed turn into a new session"),
    SlashCommand("addon", "Create or improve a Symphony user addon", "[idea]"),
    SlashCommand("reload", "Reload configuration, skills, plugins, user addons, and MCP servers"),
    SlashCommand("addons", "List loaded and failed user addons"),
    SlashCommand("compact", "Keep recent messages and compact saved context"),
    SlashCommand("status", "Show session, model, and context details"),
    SlashCommand("dashboard", "Show live agents and their CPU, memory, and disk"),
    SlashCommand("context", "Inspect active model context"),
    SlashCommand("session", "Inspect session images, compactions, memory, and recorded events"),
    SlashCommand("learning", "Browse curated memory topics and pending captures"),
    SlashCommand("installed", "View installed skills and plugins"),
    SlashCommand("mcp", "View MCP servers and tools; sign in or reconnect", "[action server]"),
    SlashCommand("skills", "List or manage skills: add, remove, enable, disable, mode, update", "[command]"),
    SlashCommand("plugins", "List or manage plugins: add, remove, enable, disable, update, marketplace", "[command]"),
    SlashCommand("diff", "Open the current workspace diff in a modal"),
    SlashCommand("clear", "Clear the visible transcript"),
    SlashCommand("help", "Show available slash commands"),
    SlashCommand("quit", "Exit Symphony"),
)


def command_matches(
    value: str,
    *,
    include_effort: bool = True,
    extra: Iterable[SlashCommand] = (),
) -> tuple[SlashCommand, ...]:
    """Match built-in commands, then ``extra`` (addon commands and skill triggers)."""
    if not value.startswith("/") or " " in value:
        return ()
    prefix = value[1:].lower()
    return tuple(
        command
        for command in (*SLASH_COMMANDS, *extra)
        if command.name.lower().startswith(prefix)
        and (include_effort or command.name != "effort")
    )


def personality_options() -> tuple[PersonalityOption, ...]:
    return tuple(
        PersonalityOption(
            item.id,
            item.name,
            item.description or item.system_addon.split(".", 1)[0],
        )
        for item in load_personalities()
    )


def find_personality(
    value: str,
    personalities: Iterable[PersonalityOption] | None = None,
) -> Optional[PersonalityOption]:
    options = personality_options() if personalities is None else personalities
    needle = value.strip().lower()
    if not needle:
        return None
    matches = [
        item
        for item in options
        if needle in {item.id.lower(), item.label.lower(), item.id.replace("_", " ").lower()}
    ]
    return matches[0] if len(matches) == 1 else None


def personality_matches(
    value: str,
    personalities: Iterable[PersonalityOption] | None = None,
) -> tuple[PersonalityOption, ...]:
    options = personality_options() if personalities is None else personalities
    needle = value.strip().lower()
    return tuple(
        item
        for item in options
        if not needle
        or needle in item.id.lower()
        or needle in item.label.lower()
        or needle in item.id.replace("_", " ").lower()
    )
