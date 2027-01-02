"""Slash command dispatcher for the Symphony TUI."""

from __future__ import annotations

from typing import TYPE_CHECKING

from coding_agent.agent import build_agent
from coding_agent.commands.extension_slash import COMMANDS, run_extension_slash
from coding_agent.config.catalog import SLASH_COMMANDS, model_supports_effort
from coding_agent.config.credentials import OFFLINE_HINT, load_provider_env
from coding_agent.extensions.skills.invoke import skill_slash_commands
from coding_agent.extensions.user_addons.surface import addons_report
from coding_agent.extensions.user_addons.tool_changes import tool_change_notice
from coding_agent.tui.pickers import (
    OVERRIDE_NOTE,
    compact_context,
    open_compaction_picker,
    open_effort_picker,
    restore_effort,
    select_compaction,
    select_effort,
    select_model,
    select_personality,
    select_theme,
    show_context,
    show_installed,
    show_model_picker,
    show_personality_picker,
    show_status,
    show_theme_picker,
    theme_entries,
)
from coding_agent.tui.session_ops import (
    BUSY_SWITCH_NOTICE,
    QUEUED_AFTER_FORK_NOTICE,
    fork_into,
    fork_session,
    on_provider_onboard,
    open_provider_onboard,
    reload_after_provider,
    reload_project,
    resume_session,
    start_new_session,
)

if TYPE_CHECKING:
    from coding_agent.tui.app import CodingAgentApp


class CommandManager:

    def __init__(self, app: CodingAgentApp) -> None:
        self.app = app

    async def run(self, value: str) -> None:
        command, _, argument = value[1:].partition(" ")
        command = command.lower().strip()
        argument = argument.strip()
        app = self.app

        if command in {"quit", "exit"}:
            app.exit()
        elif command == "help":
            commands = SLASH_COMMANDS
            if app._agent is not None:
                commands = (
                    *commands,
                    *app._agent.user_addons.surface.slash_commands,
                    *skill_slash_commands(app._agent),
                )
            if app._agent is not None and not model_supports_effort(
                app._agent.harness.model_id
            ):
                commands = tuple(item for item in commands if item.name != "effort")
            lines = [f"{item.usage:<24} {item.description}" for item in commands]
            app.add_notice("Slash commands\n" + "\n".join(lines))
        elif command == "status":
            show_status(app)
        elif command == "dashboard":
            app.action_dashboard()
        elif command == "stats":
            from coding_agent.tui.screens.stats import StatsModal

            selected_year: int | None = None
            if argument:
                try:
                    selected_year = int(argument)
                except ValueError:
                    app.add_notice(f"Invalid year: {argument}. Use /stats or /stats 2026.", "warning")
                    return
                if not 1970 <= selected_year <= 9999:
                    app.add_notice(f"Invalid year: {argument}. Use a four-digit year.", "warning")
                    return
            app.push_screen(StatsModal(year=selected_year))
        elif command == "usage":
            from coding_agent.tui.screens.usage import UsageScreen

            model_id = app._ui_state.model_id or app.model_id or ""
            app.push_screen(UsageScreen(model_id.split(":", 1)[0]))
        elif command == "context":
            await show_context(app)
        elif command == "learning":
            from coding_agent.tui.screens.learning import LearningModal

            agent = app._agent
            app.push_screen(LearningModal(
                app.workspace,
                session_id=agent.session_id if agent is not None else None,
                store=agent.learning_store if agent is not None else None,
            ))
        elif command == "mcp" and not argument:
            from coding_agent.tui.mcp import open_mcp_modal

            open_mcp_modal(app)
        elif command == "mcp":
            if app._agent is None:
                app.add_notice(OFFLINE_HINT, "error")
            else:
                from coding_agent.commands.mcp_slash import run_mcp_command

                agent = app._agent

                async def mcp_command() -> None:
                    app.add_notice(await run_mcp_command(
                        agent.mcp, argument, reload=agent.reload_mcp, subscriptions=agent.subscriptions))

                app.run_worker(mcp_command(), group="mcp-command")
        elif command in COMMANDS and not argument:
            show_installed(app)
        elif command == "effort":
            if argument and app._agent is not None and model_supports_effort(app._agent.harness.model_id):
                select_effort(app, argument)
            else:
                open_effort_picker(app)
        elif command == "autocompact":
            if argument and app._agent is not None:
                select_compaction(app, argument)
            else:
                open_compaction_picker(app)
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
            app.run_worker(
                compact_context(app), name="compact", exclusive=True, group="compact"
            )
        elif command == "diff":
            from coding_agent.tui.screens.diff import DiffModal

            app.push_screen(DiffModal(app.workspace))
        elif app._agent.user_addons.surface.command(command) is not None:
            app.add_notice(await app._agent.user_addons.run_command(command, argument) or "")
        else:
            app.add_notice(f"Unknown command: /{command}. Type /help to see commands.", "warning")


__all__ = [
    "BUSY_SWITCH_NOTICE",
    "CommandManager",
    "OVERRIDE_NOTE",
    "QUEUED_AFTER_FORK_NOTICE",
    "build_agent",
    "compact_context",
    "fork_into",
    "fork_session",
    "load_provider_env",
    "on_provider_onboard",
    "open_compaction_picker",
    "open_effort_picker",
    "open_provider_onboard",
    "reload_after_provider",
    "reload_project",
    "restore_effort",
    "resume_session",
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
    "start_new_session",
    "theme_entries",
    "tool_change_notice",
]
