"""Slash-command handlers for the TUI."""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Awaitable, Callable, TYPE_CHECKING

from core_ai.providers.catalog import PROVIDERS, configured_provider_ids
from textual.containers import Container
from textual.widgets import Static

from coding_agent.addons.manager.report import addons_report
from coding_agent.addons.manager.tool_changes import tool_change_notice
from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.addons.persistence.presentation import session_images
from coding_agent.agent import build_agent
from coding_agent.commands.catalog import (
    SLASH_COMMANDS,
    effort_options_for_model,
    find_model,
    find_personality,
    model_info,
    model_options,
    model_supports_effort,
    personality_options,
)
from coding_agent.commands.extension_slash import COMMANDS, run_extension_slash
from coding_agent.commands.installed import discover, saved_config
from coding_agent.commands.themes_cli import available_themes, choose_theme
from coding_agent.config.config import ensure_spawn_settings
from coding_agent.child_threads import ChildRunning, UnknownChild
from coding_agent.config.credentials import OFFLINE_HINT, load_provider_env
from coding_agent.config.paths import DEFAULT_THEME, user_theme_path
from coding_agent.tui.base import ModalBase, ModalCloseButton, ModalScroll
from coding_agent.tui.chrome import SessionChrome
from coding_agent.tui.images import ImageAttachment, image_summary
from coding_agent.tui.modals import ContextModal, ExtensionsModal, LearningModal, ThemeEntry, ThemePickerScreen
from coding_agent.tui.panels import DiffModal
from coding_agent.tui.startup import ProviderOnboardScreen
from coding_agent.tui.theme import CONTENT_MODAL_CSS, ThemePalette, palette_for, selected_palette
from core_ai import find_provider, get_provider
from core_harness import estimate_text_tokens

if TYPE_CHECKING:
    from coding_agent.tui.app import CodingAgentApp


OVERRIDE_NOTE = "Your theme.toml overrides every theme, so previews will not change the colors."


def theme_entries(app: CodingAgentApp) -> tuple[ThemeEntry, ...]:
    entries = [ThemeEntry(DEFAULT_THEME, "Symphony", None)]
    for theme in available_themes(app.workspace, app.config):
        entries.append(ThemeEntry(theme.qualified_name, theme.base, palette_for(theme)))
    return tuple(entries)


def select_theme(app: CodingAgentApp, argument: str) -> None:
    """Use the theme ``argument`` names and save it."""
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
    """Preview themes as the highlight moves; Enter saves one, Esc puts the old one back."""
    entries = theme_entries(app)
    previous: ThemePalette | None = app._palette
    note = OVERRIDE_NOTE if user_theme_path().is_file() else ""

    def chosen(name: str | None) -> None:
        if name is None:
            app.show_theme(previous)
            return
        select_theme(app, name)

    app.push_screen(ThemePickerScreen(entries, app.config.theme, app.show_theme, note), chosen)


BUSY_SWITCH_NOTICE = "Finish or cancel the current run before opening another conversation."


class SessionModal(ModalBase[None]):
    """Durable session archive, including images saved beside the transcript."""

    CSS = CONTENT_MODAL_CSS

    def __init__(self, report: str, root: Path | None = None) -> None:
        super().__init__()
        self.report = report
        self.root = root

    def compose(self):  # type: ignore[no-untyped-def]
        with Container(id="content-pane", classes="modal-pane"):
            yield ModalCloseButton("Esc", id="modal-close")
            yield Static("Session archive", id="content-title")
            with ModalScroll(id="content-body", classes="modal-body"):
                yield Static(self.report, markup=False)
                for index, path in enumerate(session_images(self.root) if self.root else [], 1):
                    yield Static(f"Image {index} · {path.name}", markup=False)
                    try:
                        image = ImageAttachment.from_path(path, f"[Image {index}]")
                        yield Static(image_summary(image), markup=False)
                    except OSError:
                        yield Static("Image is unavailable.")
            yield Static("↑↓ scroll   ·   Esc close", classes="modal-footer")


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
        overrides={"last_model": selected.id, "model_pinned": True},
    )
    if not model_supports_effort(selected.id):
        agent.harness.reasoning_effort = None
    if agent.learning_loop is not None:
        agent.learning_loop.model_id = selected.id
    app.model_id = selected.id
    app._ui_state.model_id = selected.id
    app._ui_state.set_context_limit(agent.harness.state.context_limit(selected.id))
    app.query_one("#topbar").set_context(app.workspace, selected.id)
    app._set_status("")
    app.add_update(f"Model switched to {selected.label} · {selected.id}")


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
    value = argument.strip().lower()
    efforts = effort_options_for_model(app._agent.harness.model_id)
    supported = {option.id for option in efforts}
    if value not in supported:
        choices = ", ".join(option.id for option in efforts)
        app.add_notice(f"Unknown effort: {argument}. Choose: {choices}", "warning")
        return
    app._agent.harness.reasoning_effort = None if value == "default" else value
    label = next(option.label for option in efforts if option.id == value)
    app.add_update(f"Reasoning effort set to {label}")


def show_effort_picker(app: CodingAgentApp) -> None:
    efforts = effort_options_for_model(app._agent.harness.model_id)
    if not efforts:
        app.add_notice("The active model does not support effort settings.", "warning")
        return
    prompt = app.query_one("#prompt")
    prompt.value = "/effort "
    prompt.cursor_position = len(prompt.value)
    current = app._agent.harness.reasoning_effort or "default"
    app.query_one("#slash-menu").set_efforts(efforts, current)


def show_installed(app: CodingAgentApp) -> None:
    """Open the extensions screen for the running agent, or the saved setup when there is none."""
    agent = app._agent
    if agent is None:
        skills, plugins = discover(app.workspace)
        budget = saved_config(app.workspace).skills.max_context_tokens
    else:
        skills, plugins, budget = agent.skills, agent.plugins, agent.config.skills.max_context_tokens
    app.push_screen(ExtensionsModal(
        skills.catalog, plugins.plugins, plugins.diagnostics + skills.diagnostics, budget=budget,
    ))


async def reload_project(app: CodingAgentApp) -> None:
    """Reload environment-backed agent configuration in the current session."""
    previous_agent = app._agent
    previous_effort = previous_agent.harness.reasoning_effort if previous_agent is not None else None
    session_id = previous_agent.session_id if previous_agent is not None else app.session_id
    try:
        load_provider_env(app.workspace)
        reloaded_config = ensure_spawn_settings(app.workspace)
        reloaded_config.unattended = app.config.unattended
        reloaded_agent = build_agent(
            workspace=app.workspace,
            sink=app.sink,
            model_id=app.model_id,
            session_id=session_id,
            enable_learning=app.enable_learning,
            config=reloaded_config,
            client="tui",
            profile_name=app.profile_name,
        )
        from coding_agent.protocols.commands import load_state

        load_state(reloaded_agent)
        reloaded_model = reloaded_agent.harness.model_id
        reloaded_info = model_info(reloaded_model)
        reloaded_agent.harness.reasoning_effort = (
            None
            if reloaded_info is not None and not model_supports_effort(reloaded_model)
            else previous_effort
        )
        if previous_agent is not None:
            previous_addons = previous_agent.user_addons.surface.tool_names
            previous_agent.dispose_user_addons()
        else:
            previous_addons = frozenset()
        app._agent = reloaded_agent
        app.config = reloaded_config
        app._model_options = model_options(reloaded_agent.registry.namespaces())
        app.session_id = reloaded_agent.session_id

        if previous_agent is not None and previous_agent.learning_loop is not None:
            previous_agent.learning_loop.cancel()

        model_id = reloaded_agent.harness.model_id
        app._ui_state.model_id = model_id
        context_limit = reloaded_agent.harness.state.context_limit(model_id)
        app._ui_state.set_context_limit(context_limit)
        app.query_one("#topbar").set_context(app.workspace, model_id)
        app._set_status("")
        app.invalidate_workspace_caches()
        app.add_update("Configuration reloaded.")
        surface = reloaded_agent.user_addons.surface
        app.add_notice(f"Addons: {tool_change_notice(previous_addons, surface.tool_names)}")
        for notice in surface.notices:
            app.add_notice(notice, "warning")
        app.query_one("#prompt").focus()
    except Exception as exc:  # noqa: BLE001
        app._agent = previous_agent
        app.add_notice(f"Reload failed · {exc}", "error")


async def start_new_session(app: CodingAgentApp) -> None:
    agent = app._agent
    assert agent is not None
    # Background jobs and subagents belong to the conversation being left. Stop
    # them and drop their queued results so they cannot answer into the new one.
    await agent.harness.shutdown_children()
    agent.harness.drain_child_results()
    session_id = str(uuid.uuid4())
    app.session_id = session_id
    agent.bind_session(session_id)
    app._claim_session(session_id)
    store = agent.session_store
    if store is not None:
        store.remember_workspace(session_id, app.workspace)
    app._ui_state.model_id = agent.harness.model_id
    app.reset_session_chrome(
        SessionChrome(context_limit=agent.harness.state.context_limit(agent.harness.model_id))
    )
    app.action_clear_transcript()
    app.add_notice(f"New conversation · {session_id[:8]}", "success")


async def resume_session(app: CodingAgentApp, session_id: str) -> None:
    """Open a saved conversation in place, as ``symphony --resume`` would at startup."""
    agent = app._agent
    if agent is None:
        app.add_notice(OFFLINE_HINT, "error")
        return
    if app._busy:
        app.add_notice(BUSY_SWITCH_NOTICE, "warning")
        return
    if session_id == agent.session_id:
        return
    store = agent.session_store
    saved_workspace = store.session_workspace(session_id) if store is not None else ""
    if saved_workspace and Path(saved_workspace).resolve() != app.workspace:
        workspace = Path(saved_workspace).resolve()
        if not workspace.is_dir():
            app.add_notice(f"Cannot resume: workspace no longer exists · {workspace}", "error")
            return
        try:
            app._claim_session(session_id)
        except RuntimeError:
            app.add_notice("That conversation is open in another Symphony window.", "warning")
            return
        app.exit((workspace, session_id))
        return
    # Claim the session first: if another window owns it, nothing here has changed yet.
    try:
        app._claim_session(session_id)
    except RuntimeError:
        app.add_notice("That conversation is open in another Symphony window.", "warning")
        return
    await agent.harness.shutdown_children()
    agent.harness.drain_child_results()
    app.session_id = session_id
    agent.bind_session(session_id)
    app._ui_state.model_id = agent.harness.model_id
    app.action_clear_transcript()
    app.load_session_history()  # a worker: it paints the history as it loads
    app.query_one("#prompt").focus()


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
    """Run the harness-mounted compactor on the saved conversation.

    The agent emits ``compaction_*`` events. The presenter turns those into a
    banner above the composer (starting, then compacted) and refreshes the
    footer metrics. Call this from a worker: awaiting the model call on the
    message pump freezes the screen until it returns. The refresh after the
    await keeps the footer current even when no event changed the chrome
    snapshot. The banner does not cover the transcript.
    """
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


class CommandManager:
    """Parse slash commands and run the matching handler."""

    def __init__(self, app: CodingAgentApp) -> None:
        self.app = app


    async def run(self, value: str) -> None:
        command, _, argument = value[1:].partition(" ")
        command = command.lower().strip()
        argument = argument.strip()
        app = self.app

        if command in {"quit", "exit"}:
            app.exit()
        elif command == "clear":
            app.action_clear_transcript()
        elif command == "help":
            commands = SLASH_COMMANDS
            if app._agent is not None:
                commands = (*commands, *app._agent.user_addons.surface.slash_commands)
            if app._agent is not None and not model_supports_effort(
                app._agent.harness.model_id
            ):
                commands = tuple(item for item in commands if item.name != "effort")
            lines = [f"{item.usage:<24} {item.description}" for item in commands]
            app.add_notice("Slash commands\n" + "\n".join(lines))
        elif command == "status":
            show_status(app)
        elif command == "perf":
            if app._agent is None or app._presenter is None:
                app.add_notice("No latency samples for this session yet.")
            else:
                app.add_notice(app._presenter.performance.report(app._agent.session_id))
        elif command == "dashboard":
            app.action_dashboard()
        elif command == "usage":
            from coding_agent.tui.modals import UsageScreen

            app.push_screen(UsageScreen())
        elif command == "context":
            await show_context(app)
        elif command == "session":
            if app._agent is None:
                app.add_notice(OFFLINE_HINT, "error")
            else:
                from coding_agent.addons.persistence.presentation import session_report

                store = app._agent.persistence
                root = store.session_dir(app._agent.session_id) if isinstance(store, JsonlPersistence) else None
                app.push_screen(SessionModal(await session_report(app._agent), root))
        elif command == "learning":
            agent = app._agent
            app.push_screen(LearningModal(
                app.workspace,
                session_id=agent.session_id if agent is not None else None,
                store=agent.learning_store if agent is not None else None,
            ))
        elif command in {"installed", "extensions"} or (command in COMMANDS and not argument):
            show_installed(app)
        elif command == "effort":
            if app._busy:
                app.add_notice("/effort is unavailable while a turn is running.", "warning")
            elif app._agent is None:
                app.add_notice(OFFLINE_HINT, "error")
            elif not model_supports_effort(app._agent.harness.model_id):
                app.add_notice("The active model does not support effort settings.", "warning")
            elif argument:
                select_effort(app, argument)
            else:
                show_effort_picker(app)
        elif command == "addons":
            if app._agent is None:
                app.add_notice(OFFLINE_HINT, "error")
            else:
                runtime = app._agent.user_addons
                app.add_notice(addons_report(runtime.surface, runtime.hook_failures))
        elif command == "reload" and app._busy:
            app._reload_queued = True
            app.add_notice("Reload queued · it applies when the current run ends.")
        elif app._busy:
            app.add_notice(f"/{command} is unavailable while a turn is running.", "warning")
        elif command == "reload":
            await reload_project(app)
        elif command in {"login", "provider"}:
            open_provider_onboard(app, argument)
        elif command == "theme":
            select_theme(app, argument) if argument else show_theme_picker(app)
        elif command in COMMANDS:
            outcome = await run_extension_slash(command, argument, app.workspace, app._agent)
            app.add_notice(outcome.text, "info" if outcome.ok else "error")
        elif app._agent is None:
            app.add_notice(OFFLINE_HINT, "error")
        elif command == "new":
            await start_new_session(app)
        elif command == "fork":
            await fork_session(app)
        elif command == "model":
            select_model(app, argument) if argument else show_model_picker(app)
        elif command == "personality":
            select_personality(app, argument) if argument else show_personality_picker(app)
        elif command == "compact":
            # The model call can take a while. Awaiting it here holds the
            # Textual message pump: the banner never paints and keys do nothing.
            app.run_worker(
                compact_context(app), name="compact", exclusive=True, group="compact"
            )
        elif command == "diff":
            app.push_screen(DiffModal(app.workspace))
        elif app._agent.user_addons.surface.command(command) is not None:
            app.add_notice(await app._agent.user_addons.run_command(command, argument) or "")
        else:
            app.add_notice(f"Unknown command: /{command}. Type /help to see commands.", "warning")


def open_provider_onboard(app: CodingAgentApp, argument: str = "") -> None:
    initial = None
    if argument:
        selected = find_provider(argument)
        if selected is None:
            app.add_notice(
                f"Unknown provider: {argument}. Choose {', '.join(spec.id for spec in PROVIDERS)}.",
                "warning",
            )
            return
        initial = selected.id
    app.push_screen(
        ProviderOnboardScreen(app.workspace, initial_provider=initial),
        lambda providers: on_provider_onboard(app, providers),
    )


def on_provider_onboard(app: CodingAgentApp, providers: tuple[str, ...] | None) -> None:
    if providers is None:
        app.query_one("#prompt").focus()
        return
    current = set(configured_provider_ids())
    if not current:
        if app._agent is None:
            app.add_notice(OFFLINE_HINT, "warning")
        return
    app.run_worker(reload_after_provider(app), exclusive=False)


async def reload_after_provider(app: CodingAgentApp) -> None:
    from coding_agent.tui.commands import reload_project

    await reload_project(app)
    current = configured_provider_ids()
    if not current:
        return
    labels = ", ".join(get_provider(provider_id).label for provider_id in current)
    app.add_update(f"Providers ready · {labels}. Use /model to switch.")


# --- /fork -------------------------------------------------------------------

QUEUED_AFTER_FORK_NOTICE = "Your message sent during the fork is waiting · Send now or Edit it above the composer"


async def fork_session(app: CodingAgentApp) -> None:
    """Copy this conversation through its latest completed turn and switch into it.

    An unfinished turn is not included.
    """
    agent = app._agent
    if agent is None:
        app.add_notice(OFFLINE_HINT, "error")
        return
    store = agent.persistence
    if not isinstance(store, JsonlPersistence):
        app.add_notice("This session cannot be forked.", "warning")
        return
    await fork_into(app, lambda: store.fork_session(agent.session_id))


async def _write_fork(app: CodingAgentApp, fork: Callable[[], Awaitable[tuple[str, int]]]) -> str | None:
    """The new session id, or None after telling the user why the fork failed."""
    try:
        new_id, _selected = await fork()
    except (ChildRunning, UnknownChild) as exc:
        app.add_notice(str(exc), "warning")
        return None
    except (OSError, ValueError) as exc:
        missing = "not found" in str(exc)
        app.add_notice("No completed turn to fork from yet." if missing else f"Fork failed · {exc}",
                       "warning" if missing else "error")
        return None
    return new_id


async def fork_into(app: CodingAgentApp, fork: Callable[[], Awaitable[tuple[str, int]]]) -> None:
    """Run ``fork`` (``/fork``, or ``f`` on a finished subagent) and resume the new session.

    Refused while a turn runs. The app stays busy for the whole fork, so a
    message sent meanwhile is queued instead of starting a turn, and the new
    session is always opened once it exists. ``_forking`` tells Esc there is
    no run to cancel. A message queued during the fork is not sent on its
    own: the new conversation's history is still loading, and the user wrote
    it before seeing that conversation, so it waits in the queue row.
    """
    if app._busy:
        app.add_notice(BUSY_SWITCH_NOTICE, "warning")
        return
    queued_before = len(app._queued_turns)
    app._busy = app._forking = True
    try:
        new_id = await _write_fork(app, fork)
    finally:
        app._busy = app._forking = False
    if new_id is not None:
        # No await between releasing busy and resume_session's own busy check.
        await resume_session(app, new_id)
        if app.session_id == new_id:
            app.add_notice(f"Forked · {new_id[:8]}", "success")
    if len(app._queued_turns) > queued_before:
        app.add_notice(QUEUED_AFTER_FORK_NOTICE, "warning")
