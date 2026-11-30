"""A conversation-first Textual interface for the Symphony coding agent."""

from __future__ import annotations

import os
import time
import traceback
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.screen import ModalScreen
from textual.timer import Timer

from coding_agent.config import ensure_spawn_settings
from coding_agent.config.credentials import OFFLINE_HINT, load_provider_env
from coding_agent.addons.persistence.active import SessionLease, claim_session
from coding_agent.tui.chrome import ComposerOverlay, StatusBar, TopBar
from coding_agent.commands.catalog import model_options
from coding_agent.tui.composer import (
    Composer,
    PromptInput,
    QueuedPrompt,
    QueuedTurn,
    SlashMenu,
)
from coding_agent.tui.composer.surface import ComposerSurface
from coding_agent.tui.runtime import (
    EventPresenter,
    SubagentRecord,
    TextualEventSink,
    UiRunState,
)
from coding_agent.tui.runtime.subagent import SubagentSurface
from coding_agent.tui.runtime.turn import TurnSurface
from coding_agent.tui.screens.ask import QuestionSurface
from coding_agent.tui.screens.file_selector import WorkspaceFileIndex
from coding_agent.tui.screens.modal import ModalBase
from coding_agent.tui.terminal_title import TerminalTitleSurface
from coding_agent.tui.theme import APP_CSS, SYMPHONY_RICH_THEME
from coding_agent.tui.theme.active import effective_palette, load_active_theme, publish_theme, selected_palette
from coding_agent.tui.theme.load import ThemeConfigError, ThemeDocument, theme_signature
from coding_agent.tui.theme.plugin_palette import ThemePalette
from coding_agent.tui.tools import ToolCallModal, ToolCallSummary, ToolCallWidget
from coding_agent.tui.tools.images import dropped_image_paths
from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.tui.transcript.welcome import WelcomeSummary
from coding_agent.tui.transcript import (
    AssistantMessage,
    ReasoningWidget,
    RunProcess,
    ThinkingStatus,
    TranscriptScroll,
    TranscriptSurface,
    Welcome,
)
from core_ai import has_configured_provider
from core_harness import Answer, Interrupt, Op

if TYPE_CHECKING:
    from coding_agent.addons.voice import VoiceAddon
    from coding_agent.agent import CodingAgent
    from coding_agent.tui.commands.manager import CommandManager
    from coding_agent.tui.composer.voice import VoiceCapture, VoiceTranscriber
    from coding_agent.tui.composer.voice_mode import VoiceSession


def _paste_might_be_images(text: str) -> bool:
    """True when a paste is short enough to be a file drop naming an image.

    No filesystem access. Ordinary text, including large pastes, fails here
    on length or on a missing image suffix.
    """
    if not text or len(text) > 4096:
        return False
    lowered = text.lower()
    return any(suffix in lowered for suffix in _IMAGE_DROP_SUFFIXES)


_IMAGE_DROP_SUFFIXES = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".tif",
    ".tiff",
)


class CodingAgentApp(
    TranscriptSurface,
    SubagentSurface,
    QuestionSurface,
    ComposerSurface,
    TurnSurface,
    TerminalTitleSurface,
    App[None],
):
    """Full-screen chat transcript backed by core_harness events."""

    CSS = APP_CSS
    # Keep terminal mouse drag selection enabled for transcript content.
    ALLOW_SELECT = True

    BINDINGS = [
        Binding("ctrl+g", "subagents", "Subagents", show=False),
        Binding("ctrl+b", "dashboard", "Agents", show=False),
        Binding("ctrl+d", "quit", "Quit", show=False),
        Binding("ctrl+q", "quit", "Quit", show=False),
        Binding("ctrl+l", "clear_transcript", "Clear", show=False),
        Binding("ctrl+y", "copy_selection", "Copy selection", show=False),
        Binding("ctrl+a", "voice", "Voice", show=False, priority=True),
        Binding("escape", "cancel_voice", "Leave voice", show=False, priority=True),
        Binding("escape", "cancel_run", "Cancel", show=True, priority=True),
        Binding("ctrl+x", "cancel_run", "Cancel", show=False, priority=True),
    ]

    TITLE = "Symphony"

    def __init__(
        self,
        *,
        workspace: str | Path = ".",
        model_id: Optional[str] = None,
        session_id: Optional[str] = None,
        enable_learning: Optional[bool] = None,
        enable_jev: Optional[bool] = None,
        unattended: bool = False,
        profile_name: Optional[str] = None,
    ) -> None:
        super().__init__()
        self.profile_name = profile_name
        self.workspace = Path(workspace).resolve()
        self.model_id = model_id
        self.session_id = session_id
        self._resumed = session_id is not None
        self.enable_learning = enable_learning
        self.enable_jev = enable_jev
        self.jev_rule = ""
        overrides: dict[str, Any] = {}
        if enable_learning is not None:
            overrides["learning"] = {"enabled": enable_learning}
        if enable_jev is not None:
            overrides["evaluation"] = {"enabled": enable_jev}
        if unattended:
            overrides["unattended"] = True
        self.config = ensure_spawn_settings(
            self.workspace, overrides=overrides or None
        )
        self.sink = TextualEventSink(workspace=self.workspace)
        self._agent: Optional[CodingAgent] = None
        # The session this window holds; another process cannot open it meanwhile.
        self._session_lease: SessionLease | None = None
        self._busy = False
        # Set once the agent is built; the start screen reads it.
        self.welcome_summary: WelcomeSummary | None = None
        self._escape_confirm_until = 0.0
        self._reload_queued = False
        # Prompts submitted while a turn is running are dispatched FIFO.
        self._queued_turns: list[QueuedTurn] = []
        self._init_runtime_state()

    def queue_turn(self, turn: QueuedTurn) -> None:
        """Add a follow-up prompt and refresh the queue control."""
        self._queued_turns.append(turn)
        self.query_one("#queued-prompt-row", QueuedPrompt).refresh_queue(self._queued_turns)

    def pop_queued_turn(self) -> QueuedTurn:
        """Remove and return the oldest queued prompt."""
        turn = self._queued_turns.pop(0)
        self.query_one("#queued-prompt-row", QueuedPrompt).refresh_queue(self._queued_turns)
        return turn

    def _init_runtime_state(self) -> None:
        self._ui_state = UiRunState()
        self._presenter: Optional[EventPresenter] = None
        self._assistant: Optional[AssistantMessage] = None
        self._thinking: Optional[ThinkingStatus] = None
        self._reasoning: Optional[ReasoningWidget] = None
        self._process: Optional[RunProcess] = None
        self._tools: dict[str, ToolCallWidget] = {}
        self._tool_groups: dict[str, ToolCallSummary] = {}
        self._open_tool_group: Optional[ToolCallSummary] = None
        self._subagents: dict[str, SubagentRecord] = {}
        self._session_artifacts: dict[Path, tuple[str, str, Path]] = {}
        self._file_index = WorkspaceFileIndex(self.workspace)
        self._pending_question_id: str | None = None
        self._pending_question_agent_id = ""
        self._pending_question_default = ""
        self._model_options = model_options()
        self._stream_flush_timer: Optional[Timer] = None
        self._stream_flush_callback: Optional[Callable[[], None]] = None
        self._run_generation = 0
        self._topbar_model: Optional[str] = None
        self._theme_signature = theme_signature()
        self._theme_timer = None
        self._palette: ThemePalette | None = None
        self._applied_css = APP_CSS
        self._voice_active = False
        self._voice_finish = False
        self._voice_text = ""
        self._voice_parts: list[str] = []
        self._voice_border_light = True
        self._voice_timer: Optional[Timer] = None
        self._voice_addon: Optional[VoiceAddon] = None
        self._voice_session: Optional[VoiceSession] = None
        self._voice_capture: Optional[VoiceCapture] = None
        self._voice_transcriber: Optional[VoiceTranscriber] = None

    @cached_property
    def _command_manager(self) -> CommandManager:
        """Slash-command handlers, loaded with their screens on the first command."""
        from coding_agent.tui.commands.manager import CommandManager

        return CommandManager(self)

    def _fatal_error(self) -> None:
        """Exit with one line instead of Textual's full traceback and locals.

        The traceback stays in the dev console. The terminal the user returns
        to shows the exception type and message only.
        """
        error = self._exception
        if error is None:
            summary = "Symphony crashed."
        else:
            detail = str(error).strip().splitlines()
            message = detail[0] if detail else ""
            summary = f"Symphony crashed: {type(error).__name__}"
            if message:
                summary = f"{summary}: {message}"
            self.log.error(traceback.format_exc())
        self.panic(summary)

    async def on_event(self, event: events.Event) -> None:
        # Textual delivers paste only to the focused widget, so a drop on the
        # transcript never reaches the composer. Claim image drops here, before
        # that forward, and leave every other event on the normal path.
        if (
            isinstance(event, events.Paste)
            and not event.is_forwarded
            and self._attach_dropped_images(event.text)
        ):
            return
        await super().on_event(event)

    def _attach_dropped_images(self, text: str) -> bool:
        """Attach a dropped image path when focus is not the composer.

        Returns True only when this paste was consumed. Non-image pastes,
        modal screens, and a focused composer return False with no filesystem
        work beyond the existing path check for a short image-like paste.
        """
        if len(self.screen_stack) != 1 or not _paste_might_be_images(text):
            return False
        paths = dropped_image_paths(text)
        if not paths:
            return False
        try:
            prompt = self.query_one("#prompt", PromptInput)
        except Exception:
            return False
        if prompt.has_focus:
            return False
        for path in paths:
            prompt._attach_image(path)
        return True

    def compose(self) -> ComposeResult:
        yield TopBar(id="topbar", background_tasks=self.background_task_count)
        with TranscriptScroll(id="transcript"):
            yield Welcome(self.workspace)
        yield SlashMenu(id="slash-menu")
        yield ComposerOverlay()
        yield QueuedPrompt(id="queued-prompt-row")
        # Approval choices sit directly above the composer, where the eye is
        # when the agent stops to ask.
        yield SlashMenu(id="approval-menu")
        yield Composer(id="composer", voice_active=lambda: self._voice_active)
        yield StatusBar(id="status")

    def on_mount(self) -> None:
        self.console.push_theme(SYMPHONY_RICH_THEME, inherit=True)
        self._restore_selected_theme()
        self.sink.bind(self)
        self._presenter = EventPresenter(
            state=self._ui_state,
            view=self,
            set_status=self._set_status,
            workspace=str(self.workspace),
            schedule_flush=self._schedule_stream_flush,
            speak=self.feed_voice,
            jev_decision=self.jev_decision,
            saved_costs=self.saved_costs,
        )
        topbar = self.query_one("#topbar", TopBar)
        topbar.set_context(self.workspace, self.model_id or os.getenv("OPENAI_MODEL", ""))
        self._update_composer_hint()
        self.query_one("#prompt", PromptInput).focus()
        # Paint the composer first. Keys typed while the agent builds wait in
        # the queue behind this callback, so none are lost.
        self.call_after_refresh(self._start_agent)

    def _start_agent(self) -> None:
        """Build the agent and fill the chrome that depends on it."""
        topbar = self.query_one("#topbar", TopBar)
        from coding_agent.agent import build_agent

        try:
            self._agent = build_agent(
                workspace=self.workspace,
                sink=self.sink,
                model_id=self.model_id,
                session_id=self.session_id,
                enable_learning=self.enable_learning,
                enable_jev=self.enable_jev,
                config=self.config,
                client="tui",
                profile_name=self.profile_name,
            )
            from coding_agent.protocols.stdio.commands import load_state

            load_state(self._agent)
            self.sink.fields.bind(self._agent)
        except Exception as exc:
            self._agent = None
            self._set_status("")
            if "explicitly start a fresh session" in str(exc):
                self.add_notice(str(exc), "error")
            elif has_configured_provider():
                self.add_notice(f"Offline · {exc}. {OFFLINE_HINT}", "error")
            else:
                self.add_notice(OFFLINE_HINT, "error")
            self.query_one("#prompt", PromptInput).focus()
            return

        self._ui_state.model_id = self._agent.harness.model_id
        self._model_options = model_options(self._agent.registry.namespaces())
        self.run_worker(self._refresh_model_catalog(), exclusive=True, group="model-catalog")
        self._ui_state.metrics.context_limit = self._agent.harness.state.context_limit(
            self._ui_state.model_id
        )
        self._ui_state.phase = "idle"
        self._ui_state.detail = "ready"
        self.session_id = self._agent.session_id
        store = self._agent.session_store
        if store is not None:
            store.client = "tui"
        if self._agent.session_id:
            self._claim_session(self._agent.session_id)
        topbar.set_context(self.workspace, self._ui_state.model_id)
        self._presenter.refresh_chrome()
        agent = self._agent
        self.welcome_summary = WelcomeSummary(
            skills=len(agent.skills.registry.skills),
            plugins=sum(1 for plugin in agent.plugins.plugins if plugin.enabled),
            personality=self.config.personality or "",
            persistence=agent.persistence if isinstance(agent.persistence, JsonlPersistence) else None,
        )
        for welcome in self.query(Welcome):
            welcome.refresh_facts()
        self._theme_timer = self.set_interval(0.5, self._reload_theme_if_changed)
        if self.session_id and self._resumed:
            self.load_session_history()
        self.query_one("#prompt", PromptInput).focus()

    async def _refresh_model_catalog(self) -> None:
        import httpx

        from core_ai.models.discovery import refresh_models

        agent = self._agent
        if agent is None:
            return
        try:
            await refresh_models(agent.registry.namespaces())
        except (ValueError, OSError, TimeoutError, httpx.HTTPError):
            return  # The shipped catalog remains available offline.
        if self._agent is agent:
            self._model_options = model_options(agent.registry.namespaces())

    def on_welcome_resume_requested(self, message: Welcome.ResumeRequested) -> None:
        message.stop()
        from coding_agent.tui.commands.manager import resume_session

        self.run_worker(resume_session(self, message.session_id), exclusive=True, group="resume-session")

    def on_status_bar_cost_breakdown_requested(self, message: StatusBar.CostBreakdownRequested) -> None:
        message.stop()
        self.show_cost_breakdown()

    def show_cost_breakdown(self) -> None:
        """Open the per-model spend for this session, from a click on the cost."""
        from coding_agent.tui.screens.cost import CostBreakdownScreen

        costs = self._ui_state.metrics.model_costs
        if not costs:
            return
        self.push_screen(CostBreakdownScreen(costs))

    def show_artifacts(self) -> None:
        """Open the latest version of each session artifact in a list."""
        from coding_agent.tui.screens.artifacts import ArtifactsScreen

        if self._session_artifacts:
            self.push_screen(ArtifactsScreen(list(self._session_artifacts.values())))

    def show_model_picker(self) -> None:
        """Open the same model list as ``/model``, from a click on the model name."""
        from coding_agent.tui.commands.manager import show_model_picker

        if self._agent is None:
            self.add_notice(OFFLINE_HINT, "error")
            return
        show_model_picker(self)

    def _restore_selected_theme(self) -> None:
        """Apply the theme saved in config. One that no longer exists falls back to the default with a notice."""
        try:
            palette = selected_palette(self.config, self.workspace)
        except ValueError as exc:
            self.add_notice(f"Theme {self.config.theme!r} is unavailable ({exc}); using the default.", "warning")
            return
        if palette is not None:
            self.show_theme(palette)

    def show_theme(self, palette: ThemePalette | None) -> None:
        """Repaint the TUI with a plugin theme's palette (None is Symphony's default).

        The user's own theme.toml still wins, so this may change nothing on screen.
        Text already in the transcript keeps the colors it was written with.
        """
        self._palette = palette
        self._apply_document(load_active_theme(palette))
        self._theme_signature = theme_signature()

    def _reload_theme_if_changed(self) -> None:
        """Repaint when ~/.symphony/theme.toml (or the packaged fallback) changes.

        A half-written or invalid file is ignored so a save in progress does
        not blank the running session. The previous theme stays up.
        """
        signature = theme_signature()
        if signature is None or signature == self._theme_signature:
            return
        try:
            document = load_active_theme(self._palette)
        except (OSError, ThemeConfigError):
            return
        self._apply_document(document)
        self._theme_signature = signature

    def _apply_document(self, document: ThemeDocument) -> None:
        publish_theme(document)
        # ANSI themes hand their terminal colors to the terminal; others convert them to RGB.
        palette = effective_palette(self._palette)
        self.ansi_color = palette is not None and palette.ansi
        # A console copies a theme's styles when it is pushed, so push the updated one again.
        self.console.pop_theme()
        self.console.push_theme(SYMPHONY_RICH_THEME, inherit=True)
        # reparse() rereads whatever is already stored. Replace the app's source
        # first, or an edit to the CSS body never reaches the widgets. Widget and
        # screen sources stay: an open picker keeps its own styles.
        sources = self.stylesheet.source
        for key in [key for key, source in sources.items() if source.content == self._applied_css]:
            del sources[key]
        self.stylesheet.add_source(document.app_css, is_default_css=True)
        self._applied_css = document.app_css
        self.stylesheet.reparse()
        for screen in self.screen_stack:
            self.stylesheet.update(screen)
            # Code views bake their colours in when built, so rebuild an open drawer.
            if isinstance(screen, ToolCallModal):
                screen.restyle()
        self.refresh(repaint=True, layout=True)
        for topbar in self.query(TopBar):
            topbar.refresh_theme()
        self._set_status("")

    def submit_op(self, op: Op) -> bool:
        """Send one operation to the agent's harness. True when it landed."""
        if self._agent is not None:
            return bool(self._agent.harness.submit(op))
        # No agent yet: a question can still be waiting on the TUI's own port.
        if isinstance(op, Answer):
            return self.sink.interaction.answer(op.request_id, op.value)
        return False

    def _cancel_active_run(self, reason: str) -> None:
        """Stop the agent turn. ``reason`` is reported on ``run_cancelled``."""
        self.sink.request_cancel(reason)
        if self.submit_op(Interrupt(reason)):
            return
        # The worker is outside ``harness.run`` (a slash command, or between
        # turns). Group must match ``run_agent``.
        self.workers.cancel_group(self, "run_agent")
        for worker in list(self.workers):
            if worker.name == "run_agent" and not worker.is_finished:
                worker.cancel()

    def action_cancel_run(self) -> None:
        if isinstance(self.screen, ModalBase):
            self.screen.action_close_modal()
            return
        elif isinstance(self.screen, ModalScreen):
            self.screen.dismiss(None)
            return
        menu = self.query_one("#slash-menu", SlashMenu)
        approval_menu = self.query_one("#approval-menu", SlashMenu)
        if not self._busy:
            menu.set_commands(())
            approval_menu.set_commands(())
            return
        already = self.sink.cancelled
        self._pending_question_id = None
        self._pending_question_default = ""
        menu.set_commands(())
        approval_menu.set_commands(())
        self._cancel_active_run("user_cancel")
        if not already:
            from coding_agent.tui.chrome.footer import update_banner

            banner = update_banner("cancelling")
            if banner is not None:
                self.add_update(*banner)
        prompt = self.query_one("#prompt", PromptInput)
        prompt.submit_on_enter = True
        prompt.disabled = False
        self._update_composer_hint()
        prompt.focus()

    def action_quit(self) -> None:
        if self._busy:
            self._cancel_active_run("quit")
        if self._agent is not None and self._agent.learning_loop is not None:
            self._agent.learning_loop.cancel()
        self.exit()

    def action_voice(self) -> None:
        """Start voice mode, or finish it. Ctrl+A and ``/voice`` both land here."""
        from coding_agent.tui.composer.voice_mode import toggle_voice

        toggle_voice(self)

    def action_cancel_voice(self) -> None:
        """Escape leaves voice mode. When voice is off, cancel the run instead."""
        if isinstance(self.screen, ModalScreen):
            self._escape_confirm_until = 0.0
            self.action_cancel_run()
            return
        if not self._voice_active:
            if not self._busy:
                self._escape_confirm_until = 0.0
                self.action_cancel_run()
            elif time.monotonic() > self._escape_confirm_until:
                self._escape_confirm_until = time.monotonic() + 3.0
                self.add_update("Press Esc again to cancel the run", "Esc again within 3 seconds")
            else:
                self._escape_confirm_until = 0.0
                self.action_cancel_run()
            return
        from coding_agent.tui.composer.voice_mode import stop_voice

        stop_voice(self, reason="toggled")

    def action_dashboard(self) -> None:
        from coding_agent.tui.screens.dashboard import AgentDashboard

        self.push_screen(AgentDashboard(
            self._agent.harness if self._agent is not None else None,
            self._agent.bash_jobs if self._agent is not None else None,
        ))

    def _claim_session(self, session_id: str) -> None:
        """Hold ``session_id`` instead of the current session; ``RuntimeError`` if another process has it.

        The new session is claimed before the old one is let go, so a refused
        claim leaves this window holding what it held.
        """
        held = self._session_lease
        if held is not None and held.session_id == session_id:
            return
        agent = self._agent
        self._session_lease = claim_session(
            session_id,
            workspace=self.workspace,
            kind="tui",
            model_id=(agent.harness.model_id or "") if agent is not None else "",
        )
        if held is not None:
            held.release()

    async def on_unmount(self) -> None:
        from coding_agent.tui.composer.voice_mode import close_voice_addon

        if self._voice_session is not None:
            # A listen() still running in a thread worker would hold the mic.
            self._voice_session.capture.close()
        # Exiting: give the audio threads a bounded moment to release the
        # devices instead of leaving them to interpreter shutdown.
        close_voice_addon(self, timeout=2.0)
        if self._session_lease is not None:
            self._session_lease.release()
            self._session_lease = None
        if self._agent is not None:
            await self._agent.harness.shutdown_children()
        if self._busy:
            self._cancel_active_run("quit")
        if self._agent is not None:
            await self._agent.shutdown()


def run_tui(
    *,
    workspace: str | Path = ".",
    model_id: Optional[str] = None,
    session_id: Optional[str] = None,
    enable_learning: Optional[bool] = None,
    enable_jev: Optional[bool] = None,
    unattended: bool = False,
    profile_name: Optional[str] = None,
) -> None:
    """Load environment configuration and launch the terminal UI."""
    workspace = Path(workspace).resolve()
    load_provider_env(workspace)
    if not has_configured_provider():
        from coding_agent.tui.screens.onboard import OnboardApp

        OnboardApp(workspace).run()
        load_provider_env(workspace)
    CodingAgentApp(
        workspace=workspace,
        model_id=model_id,
        session_id=session_id,
        enable_learning=enable_learning,
        enable_jev=enable_jev,
        unattended=unattended,
        profile_name=profile_name,
    ).run()
