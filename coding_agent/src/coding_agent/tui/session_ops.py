"""TUI session lifecycle operations: reload, new, resume, fork, and provider onboarding."""

from __future__ import annotations

import sys
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Awaitable, Callable

from core_ai.providers.credentials import configured_provider_ids
from core_ai.providers.spec import PROVIDERS

from coding_agent.agent import CodingAgent, build_agent
from coding_agent.config.catalog import model_options, supported_effort
from coding_agent.config.config import ensure_spawn_settings
from coding_agent.config.credentials import OFFLINE_HINT, load_provider_env
from coding_agent.extensions.user_addons.tool_changes import tool_change_notice
from coding_agent.runtime.children import ChildRunning, UnknownChild
from coding_agent.tui.chrome import SessionChrome
from coding_agent.tui.pickers import restore_effort
from coding_agent.tui.transcript import TranscriptSkeleton
from core_ai import find_provider, get_provider

if TYPE_CHECKING:
    from coding_agent.tui.app import CodingAgentApp

BUSY_SWITCH_NOTICE = "Finish or cancel the current run before opening another conversation."
QUEUED_AFTER_FORK_NOTICE = "Your message sent during the fork is waiting · Enter sends it, ↑ edits it"


async def reload_project(app: CodingAgentApp) -> None:
    commands_mod = sys.modules.get("coding_agent.tui.commands")
    env_loader = commands_mod.__dict__.get("load_provider_env", load_provider_env) if commands_mod else load_provider_env
    agent_builder = commands_mod.__dict__.get("build_agent", build_agent) if commands_mod else build_agent
    notice_fn = commands_mod.__dict__.get("tool_change_notice", tool_change_notice) if commands_mod else tool_change_notice

    previous_agent = app._agent
    previous_config = app.config
    previous_model_options = app._model_options
    previous_session_id = app.session_id
    previous_model_id = app._ui_state.model_id
    previous_context_limit = app._ui_state.metrics.context_limit
    reloaded_agent = None
    closed_previous_inbox = False
    session_id = previous_agent.session_id if previous_agent is not None else app.session_id
    try:
        env_loader(app.workspace)
        reloaded_config = ensure_spawn_settings(app.workspace)
        reloaded_config.unattended = app.config.unattended
        reloaded_agent = agent_builder(
            workspace=app.workspace,
            sink=app.sink,
            model_id=app.model_id,
            session_id=session_id,
            enable_learning=app.enable_learning,
            config=reloaded_config,
            client="tui",
            profile_name=app.profile_name,
        )
        if previous_agent is None:
            restore_effort(reloaded_agent, reloaded_config.last_effort)
        else:
            reloaded_agent.harness.reasoning_effort = supported_effort(
                reloaded_agent.harness.model_id, previous_agent.harness.reasoning_effort
            )
        if previous_agent is not None:
            previous_addons = previous_agent.user_addons.surface.tool_names
            previous_agent.dispose_user_addons()
        else:
            previous_addons = frozenset()
        if previous_agent is not None:
            closed_previous_inbox = True
            if isinstance(previous_agent, CodingAgent):
                await previous_agent.subscriptions.stop()
            await previous_agent.harness.inbox.close()
        app._agent = reloaded_agent
        if isinstance(reloaded_agent, CodingAgent):
            app.sink.fields.bind(reloaded_agent)
        app.config = reloaded_config
        app._model_options = model_options(reloaded_agent.registry.namespaces())
        app.session_id = reloaded_agent.session_id
        reloaded_agent.harness.inbox.serve(app)
        app.schedule_inputs_refresh()

        if previous_agent is not None and previous_agent.learning_loop is not None:
            previous_agent.learning_loop.cancel()

        model_id = reloaded_agent.harness.model_id
        app._ui_state.set_model(model_id)
        context_limit = reloaded_agent.harness.state.context_limit(model_id)
        app._ui_state.set_context_limit(context_limit)
        app._set_status("")
        app.invalidate_workspace_caches()
        if previous_agent is not None:
            if isinstance(previous_agent, CodingAgent):
                app.run_worker(previous_agent.shutdown(), exclusive=False, group="mcp-cleanup")
            else:
                app.run_worker(previous_agent.mcp.aclose(), exclusive=False, group="mcp-cleanup")
        reloaded_agent.start_mcp()
        if isinstance(reloaded_agent, CodingAgent):
            reloaded_agent.subscriptions.start()
        app.add_update("Configuration reloaded.")
        surface = reloaded_agent.user_addons.surface
        app.add_notice(f"Addons: {notice_fn(previous_addons, surface.tool_names)}")
        for notice in surface.notices:
            app.add_notice(notice, "warning")
        app.query_one("#prompt").focus()
    except Exception as exc:  # noqa: BLE001
        if isinstance(reloaded_agent, CodingAgent):
            await reloaded_agent.subscriptions.stop()
        app._agent = previous_agent
        app.config = previous_config
        app._model_options = previous_model_options
        app.session_id = previous_session_id
        app._ui_state.set_model(previous_model_id)
        app._ui_state.set_context_limit(previous_context_limit)
        app._set_status("")
        if previous_agent is not None:
            if isinstance(previous_agent, CodingAgent):
                app.sink.fields.bind(previous_agent)
            if closed_previous_inbox:
                previous_agent.harness.inbox.serve(app)
                if isinstance(previous_agent, CodingAgent):
                    previous_agent.subscriptions.start()
        if reloaded_agent is not None:
            if isinstance(reloaded_agent, CodingAgent):
                await reloaded_agent.shutdown()
            else:
                await reloaded_agent.harness.inbox.close()
        app.add_notice(f"Reload failed · {exc}", "error")


async def start_new_session(app: CodingAgentApp) -> None:
    agent = app._agent
    assert agent is not None
    await agent.harness.shutdown_children()
    session_id = str(uuid.uuid4())
    app.session_id = session_id
    agent.bind_session(session_id)
    app._claim_session(session_id)
    store = agent.session_store
    if store is not None:
        store.remember_workspace(session_id, app.workspace)
    app._ui_state.set_model(agent.harness.model_id)
    app.reset_session_chrome(
        SessionChrome(context_limit=agent.harness.state.context_limit(agent.harness.model_id))
    )
    app.action_clear_transcript()
    app.add_notice(f"New conversation · {session_id[:8]}", "success")


async def resume_session(app: CodingAgentApp, session_id: str) -> None:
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
    try:
        app._claim_session(session_id)
    except RuntimeError:
        app.add_notice("That conversation is open in another Symphony window.", "warning")
        return
    await agent.harness.shutdown_children()
    app.session_id = session_id
    agent.bind_session(session_id)
    restore_effort(agent, agent.harness.reasoning_effort)
    app._ui_state.set_model(agent.harness.model_id)
    app.reset_session_chrome(
        SessionChrome(context_limit=agent.harness.state.context_limit(agent.harness.model_id))
    )
    app.clear_transcript(TranscriptSkeleton())
    app.load_session_history()
    app.query_one("#prompt").focus()


def open_provider_onboard(app: CodingAgentApp, argument: str = "") -> None:
    from coding_agent.tui.screens.onboard import ProviderOnboardScreen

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
    await reload_project(app)
    current = configured_provider_ids()
    if not current:
        return
    labels = ", ".join(get_provider(provider_id).label for provider_id in current)
    app.add_update(f"Providers ready · {labels}. Use /model to switch.")


async def fork_session(app: CodingAgentApp) -> None:
    agent = app._agent
    if agent is None:
        app.add_notice(OFFLINE_HINT, "error")
        return
    store = agent.session_store
    if store is None:
        app.add_notice("This session cannot be forked.", "warning")
        return
    await fork_into(app, lambda: store.fork_session(agent.session_id))


async def _write_fork(app: CodingAgentApp, fork: Callable[[], Awaitable[tuple[str, int]]]) -> str | None:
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
    if app._busy:
        app.add_notice(BUSY_SWITCH_NOTICE, "warning")
        return
    agent = app._agent
    assert agent is not None
    source, inbox = app.session_id, agent.harness.inbox
    app._busy = app._forking = True
    started = time.time()
    try:
        new_id = await _write_fork(app, fork)
    finally:
        app._busy = app._forking = False
    if new_id is not None:
        await resume_session(app, new_id)
        if app.session_id == new_id:
            app.add_notice(f"Forked · {new_id[:8]}", "success")
    typed = [item.id for item in await inbox.user_items(source) if item.created_at >= started]
    if app.session_id != source:
        for item_id in typed:
            await inbox.transfer(item_id, app.session_id, session_id=source)
    if typed:
        await app.refresh_inputs()
        app.add_notice(QUEUED_AFTER_FORK_NOTICE, "warning")


__all__ = [
    "BUSY_SWITCH_NOTICE",
    "QUEUED_AFTER_FORK_NOTICE",
    "fork_into",
    "fork_session",
    "on_provider_onboard",
    "open_provider_onboard",
    "reload_after_provider",
    "reload_project",
    "resume_session",
    "start_new_session",
]
