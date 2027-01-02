"""TUI configuration pickers and session inspection actions."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from coding_agent.commands.catalog import (
    DEFAULT_EFFORT,
    compaction_label,
    compaction_options,
    effort_label,
    effort_options_for_model,
    find_model,
    find_personality,
    model_supports_effort,
    parse_compaction,
    personality_options,
    supported_effort,
)
from coding_agent.commands.installed import discover, saved_config
from coding_agent.commands.themes_cli import available_themes, choose_theme
from coding_agent.config.config import ensure_spawn_settings
from coding_agent.config.credentials import OFFLINE_HINT
from coding_agent.config.paths import DEFAULT_THEME, user_theme_path
from coding_agent.protocols.commands import apply_compaction, load_state, save_state
from coding_agent.tui.theme import ThemePalette, palette_for, selected_palette
from core_ai import get_provider
from core_harness import estimate_text_tokens

if TYPE_CHECKING:
    from coding_agent.agent import CodingAgent
    from coding_agent.tui.app import CodingAgentApp
    from coding_agent.tui.screens.theme_picker import ThemeEntry

OVERRIDE_NOTE = "Your theme.toml overrides every theme, so previews will not change the colors."


def theme_entries(app: CodingAgentApp) -> tuple[ThemeEntry, ...]:
    from coding_agent.tui.screens.theme_picker import ThemeEntry

    entries = [ThemeEntry(DEFAULT_THEME, "Symphony", None)]
    for theme in available_themes(app.workspace, app.config):
        entries.append(ThemeEntry(theme.qualified_name, theme.base, palette_for(theme)))
    return tuple(entries)


def select_theme(app: CodingAgentApp, argument: str) -> None:
    try:
        config = choose_theme(app.workspace, argument)
        palette = selected_palette(config, app.workspace)
    except ValueError as exc:
        app.add_notice(f"{exc}. Run /theme to see the themes.", "warning")
        return
    app.config = config
    app.show_theme(palette)
    app.add_update(f"Theme set to {config.theme}")
    if user_theme_path().is_file():
        app.add_notice(OVERRIDE_NOTE, "info")


def show_theme_picker(app: CodingAgentApp) -> None:
    from coding_agent.tui.screens.theme_picker import ThemePickerScreen

    entries = theme_entries(app)
    previous: ThemePalette | None = app._palette
    note = OVERRIDE_NOTE if user_theme_path().is_file() else ""

    def chosen(name: str | None) -> None:
        if name is None:
            app.show_theme(previous)
            return
        select_theme(app, name)

    app.push_screen(ThemePickerScreen(entries, app.config.theme, app.show_theme, note), chosen)


def select_model(app: CodingAgentApp, argument: str) -> None:
    agent = app._agent
    assert agent is not None
    selected = find_model(argument, app._model_options)
    if selected is None:
        app.add_notice(f"Unknown model: {argument}. Run /model to see available models.", "warning")
        return
    agent.harness.model_id = selected.id
    app.config = ensure_spawn_settings(
        app.workspace,
        config=app.config,
        overrides={"last_model": selected.id},
    )
    previous_effort = agent.harness.reasoning_effort
    agent.harness.reasoning_effort = supported_effort(selected.id, previous_effort)
    dropped = previous_effort is not None and agent.harness.reasoning_effort is None
    if dropped:
        save_state(agent, effort=DEFAULT_EFFORT)
    if agent.learning_loop is not None:
        agent.learning_loop.model_id = selected.id
    app.model_id = selected.id
    app._ui_state.set_model(selected.id)
    app._ui_state.set_context_limit(agent.harness.state.context_limit(selected.id))
    app._set_status("")
    reset = " · effort reset to default" if dropped and model_supports_effort(selected.id) else ""
    app.add_update(f"Model switched to {selected.label} · {selected.id}{reset}")


def show_model_picker(app: CodingAgentApp) -> None:
    prompt = app.query_one("#prompt")
    prompt.value = "/model "
    prompt.cursor_position = len(prompt.value)
    app.query_one("#slash-menu").set_models(app._model_options, app._agent.harness.model_id)


def select_personality(app: CodingAgentApp, argument: str) -> None:
    selected = find_personality(argument, personality_options())
    if selected is None:
        app.add_notice(
            f"Unknown personality: {argument}. Run /personality to see the catalog.",
            "warning",
        )
        return
    resolved = ensure_spawn_settings(app.workspace, overrides={"personality": selected.id})
    app.config = resolved
    agent = app._agent
    if agent is not None:
        agent.config = resolved
        agent.apply_system_prompt()
    app.add_update(f"Personality set to {selected.label}")


def show_personality_picker(app: CodingAgentApp) -> None:
    prompt = app.query_one("#prompt")
    prompt.value = "/personality "
    prompt.cursor_position = len(prompt.value)
    current = app.config.personality or ""
    app.query_one("#slash-menu").set_personalities(personality_options(), current)


def select_effort(app: CodingAgentApp, argument: str) -> None:
    agent = app._agent
    assert agent is not None
    value = argument.strip().lower()
    efforts = effort_options_for_model(agent.harness.model_id)
    chosen = next((option for option in efforts if option.id == value), None)
    if chosen is None:
        choices = ", ".join(option.id for option in efforts)
        app.add_notice(f"Unknown effort: {argument}. Choose: {choices}", "warning")
        return
    agent.harness.reasoning_effort = None if value == DEFAULT_EFFORT else value
    save_state(agent, effort=value)
    app.config = ensure_spawn_settings(
        app.workspace, config=app.config, overrides={"last_effort": agent.harness.reasoning_effort}
    )
    app._set_status("")
    timing = " · applies from the next model call" if app._busy else ""
    app.add_update(f"Reasoning effort set to {chosen.label}{timing}")


def restore_effort(agent: CodingAgent, fallback: str | None) -> None:
    agent.harness.reasoning_effort = fallback
    load_state(agent)
    agent.harness.reasoning_effort = supported_effort(agent.harness.model_id, agent.harness.reasoning_effort)


def open_effort_picker(app: CodingAgentApp) -> None:
    from coding_agent.tui.screens.levels import EffortPickerScreen

    agent = app._agent
    if agent is None:
        app.add_notice(OFFLINE_HINT, "error")
        return
    model_id = agent.harness.model_id
    efforts = effort_options_for_model(model_id)
    if not efforts:
        app.add_notice("The active model does not support effort settings.", "warning")
        return

    def chosen(value: str | None) -> None:
        if value is not None:
            select_effort(app, value)

    current = effort_label(model_id, agent.harness.reasoning_effort)
    app.push_screen(EffortPickerScreen(efforts, current, model_id.split(":", 1)[-1]), chosen)


def select_compaction(app: CodingAgentApp, argument: str) -> None:
    agent = app._agent
    assert agent is not None
    try:
        ratio = parse_compaction(argument)
    except ValueError as exc:
        app.add_notice(str(exc), "warning")
        return
    app.config = apply_compaction(agent, ratio, config=app.config)
    chosen = f"at {compaction_label(ratio)} of the context window" if ratio is not None else "off"
    timing = " · applies from the next model call" if app._busy else ""
    app.add_update(f"Auto-compact {chosen}{timing}")


def open_compaction_picker(app: CodingAgentApp) -> None:
    from coding_agent.tui.screens.levels import CompactionPickerScreen

    agent = app._agent
    if agent is None:
        app.add_notice(OFFLINE_HINT, "error")
        return

    def chosen(value: str | None) -> None:
        if value is not None:
            select_compaction(app, value)

    model_id = agent.harness.model_id
    current = compaction_label(agent.harness.state.context_compact_ratio)
    limit = agent.harness.state.context_limit(model_id)
    subject = model_id.split(":", 1)[-1] if limit else "context window unknown, so this model never compacts on its own"
    app.push_screen(CompactionPickerScreen(compaction_options(current, limit), current, subject), chosen)


def show_installed(app: CodingAgentApp) -> None:
    from coding_agent.tui.screens.extensions import ExtensionsModal

    agent = app._agent
    if agent is None:
        skills, plugins = discover(app.workspace)
        budget = saved_config(app.workspace).skills.max_context_tokens
    else:
        skills, plugins, budget = agent.skills, agent.plugins, agent.config.skills.max_context_tokens
    app.push_screen(ExtensionsModal(
        skills.catalog, plugins.plugins, plugins.diagnostics + skills.diagnostics, budget=budget,
    ))


def show_status(app: CodingAgentApp) -> None:
    if app._agent is None:
        app.add_notice("Status · offline", "warning")
        return
    metrics = app._ui_state.metrics
    context = "unknown"
    if metrics.context_limit is not None and metrics.context_left is not None:
        context = f"{metrics.context_left:,} / {metrics.context_limit:,} tokens left"
    lines = [
        "Status",
        f"model     {app._agent.harness.model_id}",
    ]
    if model_supports_effort(app._agent.harness.model_id):
        lines.append(f"effort    {app._agent.harness.reasoning_effort or 'default'}")
    lines.extend(
        [
            f"personality {app.config.personality or 'stock'}",
            f"approval  {app._agent.approval.approvals.mode}",
            f"session   {app._agent.session_id}",
            f"context   {context}",
            f"compact   {compaction_label(app._agent.harness.state.context_compact_ratio)}",
            f"current   {metrics.tokens_used:,} tokens",
            f"cumulative input   {metrics.cumulative_tokens:,} tokens",
        ]
    )
    namespaces = app._agent.registry.namespaces()
    if namespaces:
        labels = ", ".join(get_provider(provider_id).label for provider_id in namespaces)
        lines.append(f"providers {labels}")
    app.add_notice("\n".join(lines))


async def show_context(app: CodingAgentApp) -> None:
    from coding_agent.tui.screens.context import ContextModal

    if app._agent is None:
        app.add_notice("Context · offline", "warning")
        return
    report = await app._agent.context_report()
    agent = app._agent
    catalog = agent.skills.catalog
    skills_enabled = agent.config.skills.enabled
    skills = tuple(entry.skill.name for entry in catalog.entries if entry.line) if skills_enabled else ()
    skill_tokens = catalog.tokens if skills_enabled else 0
    plugins = tuple(plugin.name for plugin in agent.plugins.plugins if plugin.enabled)
    schemas = agent.harness.tool_schemas()
    tool_tokens = estimate_text_tokens(json.dumps(schemas, ensure_ascii=False)) if schemas else 0
    app.push_screen(ContextModal(report, skills=skills, skill_tokens=skill_tokens, plugins=plugins,
                                 tool_tokens=tool_tokens, tool_count=len(schemas)))


async def compact_context(app: CodingAgentApp) -> None:
    try:
        before, after = await app._agent.compact_conversation()
    except RuntimeError as exc:
        app.add_notice(f"Compact unavailable · {exc}", "warning")
        return
    if before == 0:
        app.add_notice("There is no saved conversation to compact.")
    elif before == after:
        app.add_notice(f"Context is already compact · {after} messages")
    if app._presenter is not None:
        app._presenter.refresh_chrome()


__all__ = [
    "OVERRIDE_NOTE",
    "compact_context",
    "open_compaction_picker",
    "open_effort_picker",
    "restore_effort",
    "select_compaction",
    "select_effort",
    "select_model",
    "select_personality",
    "select_theme",
    "show_context",
    "show_installed",
    "show_model_picker",
    "show_personality_picker",
    "show_status",
    "show_theme_picker",
    "theme_entries",
]
