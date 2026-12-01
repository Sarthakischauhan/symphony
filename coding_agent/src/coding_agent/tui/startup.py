"""Stand-alone apps that run before the TUI: provider onboarding, the resume picker and the update prompt."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
import asyncio

from core_ai.content import text_from_content
from core_ai.oauth import LoginCancelled, LoginFlow, save_token, start_login
from core_ai.providers.catalog import PROVIDERS, ProviderSpec, configured_provider_ids, get_provider, provider_api_key
from core_harness import COMPACTED_CONTEXT_MARK
from rich.cells import cell_len
from rich.console import Group
from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from coding_agent.addons.persistence.active import active_session_ids
from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.config.credentials import save_provider_auth, save_provider_settings
from coding_agent.tui.base import ModalBase, ModalCloseButton, dismiss_overlay
from coding_agent.tui.theme import ONBOARD_CSS, PROVIDER_MODAL_CSS, SYMPHONY_COLORS, PaletteVariables
from coding_agent.tui.theme import RESUME_CSS
from coding_agent.tui.theme import SYMPHONY_RICH_THEME


def _provider_row(spec: ProviderSpec, configured: bool) -> Option:
    content = Text("› ")
    content.append(spec.label)
    content.append("\n  ")
    if configured:
        content.append("ready", style=SYMPHONY_COLORS["string"])
        badge = spec.base_url_env if not spec.requires_key and spec.base_url_env else spec.env_key
        if spec.supports_oauth:
            badge = f"{badge} or subscription"
        content.append(f"   {badge}", style=SYMPHONY_COLORS["muted_dim"])
    else:
        content.append(spec.description, style=SYMPHONY_COLORS["muted"])
    return Option(content, id=f"provider:{spec.id}")


def _continue_row(configured: tuple[str, ...]) -> Option:
    labels = ", ".join(get_provider(provider_id).label for provider_id in configured)
    content = Text("Continue")
    content.append("\n  ")
    content.append(f"Use {labels}", style=SYMPHONY_COLORS["muted"])
    return Option(content, id="continue")


def _method_row(method_id: str, title: str, detail: str) -> Option:
    content = Text("› ")
    content.append(title)
    content.append("\n  ")
    content.append(detail, style=SYMPHONY_COLORS["muted"])
    return Option(content, id=f"method:{method_id}")


def _oauth_methods(spec: ProviderSpec) -> list[Option]:
    if spec.id == "openai":
        oauth = _method_row("oauth", "Sign in with ChatGPT", "Use a ChatGPT Plus / Pro / Codex subscription")
    elif spec.id == "anthropic":
        oauth = _method_row("oauth", "Sign in with Claude", "Paste a setup-token or browser code")
    else:
        oauth = _method_row("oauth", "Sign in with xAI", "Device login for SuperGrok / Premium+")
    if not spec.requires_key:
        key_label = "Paste endpoint"
    elif provider_api_key(spec):
        key_label = "Use existing API key"
    else:
        key_label = "Paste API key"
    return [oauth, _method_row("key", key_label, spec.env_key if spec.requires_key else spec.description)]


class ProviderWizard(Vertical):
    """Pick a provider, choose sign-in vs key, then continue."""

    class Completed(Message):
        def __init__(self, providers: tuple[str, ...]) -> None:
            super().__init__()
            self.providers = providers

    def __init__(
        self,
        workspace: str | Path,
        *,
        initial_provider: str | None = None,
        first_run: bool = False,
        **kwargs: object,
    ) -> None:
        super().__init__(**kwargs)
        self.workspace = Path(workspace)
        self.initial_provider = initial_provider
        self.first_run = first_run
        self.step: Literal["pick", "method", "key", "oauth"] = "pick"
        self._pending: str | None = None
        self._highlight_continue = False
        self._flow: LoginFlow | None = None
        self._oauth_done = False

    def compose(self) -> ComposeResult:
        yield Static("Add a provider", id="onboard-title")
        yield Static(
            "Choose where Symphony should send model calls. You can add more than one.",
            id="onboard-subtitle",
        )
        yield Static("", id="onboard-detail")
        yield OptionList(id="provider-list")
        yield Input(password=True, id="provider-key")
        yield Static("", id="onboard-error")
        yield Static(self._hint_text(), id="onboard-hint")

    def on_mount(self) -> None:
        self.query_one("#provider-key", Input).display = False
        self.query_one("#onboard-detail", Static).display = False
        if self.initial_provider:
            spec = get_provider(self.initial_provider)
            if spec.supports_oauth:
                self.show_method(self.initial_provider)
            else:
                self.show_key(self.initial_provider)
        else:
            self.show_pick()

    def show_pick(self) -> None:
        self._close_flow()
        self.step = "pick"
        self._pending = None
        self.query_one("#onboard-title", Static).update("Add a provider")
        self.query_one("#onboard-subtitle", Static).update(
            "Choose where Symphony should send model calls. You can add more than one."
        )
        self.query_one("#onboard-error", Static).update("")
        self.query_one("#onboard-detail", Static).update("")
        self.query_one("#onboard-detail", Static).display = False
        self.query_one("#provider-key", Input).display = False
        listing = self.query_one("#provider-list", OptionList)
        listing.display = True
        self._refresh_list()
        listing.focus()
        self._set_hint()

    def show_method(self, provider_id: str) -> None:
        spec = get_provider(provider_id)
        if not spec.supports_oauth:
            self.show_key(provider_id)
            return
        self._close_flow()
        self.step = "method"
        self._pending = provider_id
        self.query_one("#onboard-title", Static).update(spec.label)
        self.query_one("#onboard-subtitle", Static).update(
            "Sign in with a subscription, or use an API key."
        )
        self.query_one("#onboard-error", Static).update("")
        self.query_one("#onboard-detail", Static).display = False
        self.query_one("#provider-key", Input).display = False
        listing = self.query_one("#provider-list", OptionList)
        listing.display = True
        listing.set_options(_oauth_methods(spec))
        listing.highlighted = 0
        listing.focus()
        self._set_hint()

    def show_key(self, provider_id: str) -> None:
        spec = get_provider(provider_id)
        self._close_flow()
        self.step = "key"
        self._pending = provider_id
        key_input = self.query_one("#provider-key", Input)
        if spec.requires_key:
            self.query_one("#onboard-title", Static).update(f"{spec.label} API key")
            self.query_one("#onboard-subtitle", Static).update(
                f"Paste a key from {spec.docs_url}"
            )
            key_input.password = True
            key_input.placeholder = spec.key_placeholder
        else:
            self.query_one("#onboard-title", Static).update(f"{spec.label} endpoint")
            self.query_one("#onboard-subtitle", Static).update(spec.description)
            key_input.password = False
            key_input.placeholder = spec.default_base_url or spec.key_placeholder
        self.query_one("#onboard-error", Static).update("")
        self.query_one("#onboard-detail", Static).display = False
        self.query_one("#provider-list", OptionList).display = False
        key_input.value = ""
        key_input.display = True
        key_input.focus()
        self._set_hint()

    def show_oauth(self, provider_id: str) -> None:
        self._close_flow()
        self.step = "oauth"
        self._pending = provider_id
        self._oauth_done = False
        try:
            flow = start_login(provider_id)
        except Exception as exc:
            # Do not leave a preference behind when login could not start.
            self.show_method(provider_id)
            self.query_one("#onboard-error", Static).update(str(exc))
            return
        self._flow = flow
        prompt = flow.prompt
        self.query_one("#onboard-title", Static).update(prompt.title)
        if prompt.user_code:
            self.query_one("#onboard-subtitle", Static).update(f"Code: {prompt.user_code}")
        else:
            self.query_one("#onboard-subtitle", Static).update("Finish in the browser, or paste below.")
        detail_parts = [prompt.instructions]
        if prompt.url:
            detail_parts.append(prompt.url)
        detail_widget = self.query_one("#onboard-detail", Static)
        detail_widget.update("\n".join(detail_parts))
        detail_widget.display = True
        self.query_one("#onboard-error", Static).update("")
        self.query_one("#provider-list", OptionList).display = False
        key_input = self.query_one("#provider-key", Input)
        if prompt.kind == "device":
            key_input.display = False
        else:
            key_input.password = False
            key_input.placeholder = prompt.paste_hint
            key_input.value = ""
            key_input.display = True
            key_input.focus()
        self._set_hint()
        self.app.run_worker(self._wait_oauth(), exclusive=True)

    def finish(self) -> None:
        self._close_flow()
        self.post_message(self.Completed(configured_provider_ids()))

    def cancel(self) -> bool:
        """Handle Escape. Returns True when the host should close."""
        if self.step == "oauth":
            pending = self._pending
            self._close_flow()
            if pending:
                self.show_method(pending)
            else:
                self.show_pick()
            return False
        if self.step == "key":
            pending = self._pending
            if pending and get_provider(pending).supports_oauth:
                self.show_method(pending)
            else:
                self.show_pick()
            return False
        if self.step == "method":
            self.show_pick()
            return False
        self.finish()
        return True

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        option_id = event.option_id or ""
        if option_id == "continue":
            self.finish()
            return
        if option_id.startswith("provider:"):
            provider_id = option_id.split(":", 1)[1]
            spec = get_provider(provider_id)
            if spec.supports_oauth:
                self.show_method(provider_id)
            else:
                self.show_key(provider_id)
            return
        if option_id == "method:oauth" and self._pending:
            self.show_oauth(self._pending)
            return
        if option_id == "method:key" and self._pending:
            spec = get_provider(self._pending)
            if spec.requires_key and provider_api_key(spec):
                save_provider_auth(self._pending, "key")
                self._highlight_continue = True
                self.show_pick()
                return
            self.show_key(self._pending)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        if self.step == "oauth":
            self._submit_oauth_paste(event.value)
            return
        if self._pending is None or self.step != "key":
            return
        spec = get_provider(self._pending)
        try:
            if spec.requires_key:
                save_provider_settings(self._pending, api_key=event.value)
                save_provider_auth(self._pending, "key")
            else:
                save_provider_settings(self._pending, base_url=event.value)
        except ValueError as exc:
            self.query_one("#onboard-error", Static).update(str(exc))
            return
        self._highlight_continue = True
        self.show_pick()

    def _submit_oauth_paste(self, pasted: str) -> None:
        if self._flow is None:
            return
        try:
            token = self._flow.complete_from_paste(pasted)
        except ValueError as exc:
            self.query_one("#onboard-error", Static).update(str(exc))
            return
        except Exception as exc:
            self.query_one("#onboard-error", Static).update(str(exc))
            return
        self._finish_oauth(token)

    async def _wait_oauth(self) -> None:
        flow = self._flow
        if flow is None:
            return
        try:
            token = await asyncio.to_thread(flow.wait)
        except LoginCancelled:
            return
        except Exception as exc:
            self._oauth_failed(str(exc))
            return
        self._finish_oauth(token)

    def _oauth_failed(self, message: str) -> None:
        if self.step != "oauth":
            return
        self.query_one("#onboard-error", Static).update(message)

    def _finish_oauth(self, token: object) -> None:
        if self._oauth_done or self.step != "oauth" or self._pending is None:
            return
        from core_ai.oauth.types import OAuthToken

        if not isinstance(token, OAuthToken):
            return
        self._oauth_done = True
        save_token(self._pending, token)
        save_provider_auth(self._pending, "oauth")
        self._close_flow()
        self._highlight_continue = True
        self.show_pick()

    def _close_flow(self) -> None:
        flow = self._flow
        self._flow = None
        if flow is not None:
            flow.close()

    def _refresh_list(self) -> None:
        configured = configured_provider_ids()
        options = [_provider_row(spec, spec.id in configured) for spec in PROVIDERS]
        if configured:
            options.append(_continue_row(configured))
        listing = self.query_one("#provider-list", OptionList)
        listing.set_options(options)
        if configured and self._highlight_continue:
            listing.highlighted = listing.option_count - 1
            self._highlight_continue = False
        elif listing.option_count:
            listing.highlighted = 0

    def _hint_text(self) -> str:
        if self.step == "oauth":
            if self._flow is not None and self._flow.prompt.kind == "device":
                return "Approve in the browser   Esc back"
            return "Enter paste code   Esc back"
        if self.step == "method":
            return "↑↓ select   Enter continue   Esc back"
        if self.step == "key":
            if self._pending and not get_provider(self._pending).requires_key:
                spec = get_provider(self._pending)
                if spec.default_base_url:
                    return "Enter save (blank uses default)   Esc back"
                return "Enter save   Esc back"
            return "Enter save   Esc back"
        close = "skip" if self.first_run else "close"
        if configured_provider_ids():
            return f"↑↓ select   Enter add   Continue starts   Esc {close}"
        return f"↑↓ select   Enter add   Esc {close}"

    def _set_hint(self) -> None:
        self.query_one("#onboard-hint", Static).update(self._hint_text())


class OnboardApp(PaletteVariables, App[tuple[str, ...]]):
    """Full-screen first-run provider setup, matching the resume selector."""

    CSS = ONBOARD_CSS
    BINDINGS = [
        Binding("escape", "cancel", "skip"),
        Binding("ctrl+c", "cancel", "quit", show=False),
    ]

    def __init__(self, workspace: str | Path) -> None:
        super().__init__()
        self.workspace = Path(workspace)

    def compose(self) -> ComposeResult:
        with Container(id="onboard-page"):
            yield ProviderWizard(self.workspace, first_run=True)

    def on_mount(self) -> None:
        self.console.push_theme(SYMPHONY_RICH_THEME, inherit=True)
        wizard = self.query_one(ProviderWizard)
        if wizard.step == "pick":
            self.query_one("#provider-list", OptionList).focus()

    def on_provider_wizard_completed(self, event: ProviderWizard.Completed) -> None:
        event.stop()
        self.exit(event.providers)

    def action_cancel(self) -> None:
        wizard = self.query_one(ProviderWizard)
        if not wizard.cancel():
            return
        self.exit(configured_provider_ids())


class ProviderOnboardScreen(ModalBase[tuple[str, ...] | None]):
    """In-session overlay for `/login`."""

    CSS = PROVIDER_MODAL_CSS

    def __init__(
        self,
        workspace: str | Path,
        *,
        initial_provider: str | None = None,
    ) -> None:
        super().__init__()
        self.workspace = Path(workspace)
        self.initial_provider = initial_provider

    def compose(self) -> ComposeResult:
        with Container(id="provider-pane", classes="modal-pane"):
            yield ModalCloseButton("Esc", id="modal-close")
            yield ProviderWizard(
                self.workspace,
                initial_provider=self.initial_provider,
            )

    def on_provider_wizard_completed(self, event: ProviderWizard.Completed) -> None:
        event.stop()
        dismiss_overlay(self, event.providers)

    def action_close_modal(self) -> None:
        wizard = self.query_one(ProviderWizard)
        wizard.cancel()


@dataclass(frozen=True)
class SessionOption:
    session_id: str
    updated_at: str
    first_message: str
    message_count: int


def _relative_time(value: str) -> str:
    try:
        updated = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    seconds = max(0, int((datetime.now(timezone.utc) - updated).total_seconds()))
    if seconds < 60:
        return "just now"
    if seconds < 3_600:
        return f"{seconds // 60}m ago"
    if seconds < 86_400:
        return f"{seconds // 3_600}h ago"
    return f"{seconds // 86_400}d ago"


async def load_session_options(
    persistence: JsonlPersistence,
    *,
    closed_only: bool = True,
) -> list[SessionOption]:
    """Build display rows through the existing persistence interface.

    Active sessions are owned by a live Symphony process and listed under
    ``~/.symphony/active``. The resume picker hides them so a conversation is
    not opened twice. Pass ``closed_only=False`` to include them.
    """
    open_ids = active_session_ids() if closed_only else set()
    options: list[SessionOption] = []
    for session in await persistence.list_sessions():
        if session.session_id in open_ids:
            continue
        # JsonlPersistence computes these cheap row fields while scanning each
        # file. Avoid reparsing every transcript when opening the picker.
        if session.message_count or session.first_message:
            first_message = session.first_message or "Untitled conversation"
            message_count = session.message_count
        else:
            messages = await persistence.load_transcript(session_id=session.session_id)
            first_message = next(
                (
                    text_from_content(message.content).strip()
                    for message in messages
                    if message.role == "user"
                    and message.content
                    and not text_from_content(message.content).startswith(COMPACTED_CONTEXT_MARK)
                ),
                "Untitled conversation",
            )
            message_count = len(messages)
        options.append(
            SessionOption(session.session_id, session.updated_at, first_message, message_count)
        )
    return options


def _fit(text: str, width: int) -> str:
    """Clip by terminal cells, reserving one cell for an ellipsis."""
    if width <= 0:
        return ""
    if cell_len(text) <= width:
        return text
    if width == 1:
        return "…"
    cells = 0
    end = 0
    for character in text:
        cells += cell_len(character)
        if cells > width - 1:
            break
        end += 1
    return f"{text[:end]}…"


def _row(session: SessionOption, width: int) -> Option:
    """Title on line one and aligned metadata on line two.

    Both lines are pre-clipped. Textual otherwise wraps long titles while
    measuring every session, which makes a long resume list slow to open.
    """
    title_width = max(1, width - 3)
    meta_width = max(1, width - 3)
    title = _fit(session.first_message.replace("\n", " "), title_width)
    meta = _fit(
        f"{_relative_time(session.updated_at):<8}  {session.message_count:>6}  {session.session_id}",
        meta_width,
    )
    heading = Text(f"›  {title}", no_wrap=True, overflow="ellipsis")
    heading.highlight_words(["›"], style="bold " + SYMPHONY_COLORS["type"])
    details = Text(f"   {meta}", no_wrap=True, overflow="ellipsis", style=SYMPHONY_COLORS["muted"])
    return Option(Group(heading, details), id=session.session_id)


class ResumeApp(PaletteVariables, App[str | None]):
    """Choose a session before the conversation UI is created."""

    CSS = RESUME_CSS
    BINDINGS = [
        Binding("escape", "cancel", "quit"),
        Binding("ctrl+c", "cancel", "quit", show=False),
    ]

    def __init__(self, sessions: list[SessionOption]) -> None:
        super().__init__()
        self.sessions = sessions
        self._row_width = 0

    def compose(self) -> ComposeResult:
        with Container(id="resume-page"):
            yield Static("Resume a previous session", id="resume-title")
            yield Static("Select a conversation to continue", id="resume-subtitle")
            yield OptionList(id="resume-list")
            yield Static("↑↓ select   Enter resume   Esc quit", id="resume-hint")

    def on_resize(self, event: events.Resize) -> None:
        # Page padding is 2, row padding is 4, and the scrollbar takes 1.
        width = max(1, event.size.width - 7)
        if width == self._row_width:
            return
        self._row_width = width
        options = self.query_one("#resume-list", OptionList)
        highlighted = options.highlighted
        options.set_options(_row(session, width) for session in self.sessions)
        if self.sessions:
            options.highlighted = min(highlighted or 0, len(self.sessions) - 1)

    def on_mount(self) -> None:
        self.console.push_theme(SYMPHONY_RICH_THEME, inherit=True)
        self.query_one("#resume-list", OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.exit(event.option_id)

    def action_cancel(self) -> None:
        self.exit(None)


class UpdateApp(PaletteVariables, App[bool]):
    """Ask whether to install the newer published release."""

    CSS = RESUME_CSS + """
    #update-mark {
        color: $palette-type;
        text-style: bold;
        margin-bottom: 1;
    }
    """
    BINDINGS = [
        Binding("escape", "decline", "Not now", show=False),
        Binding("ctrl+c", "decline", "quit", show=False),
        Binding("left", "focus_previous", show=False),
        Binding("right", "focus_next", show=False),
    ]

    def __init__(self, current: str, latest: str) -> None:
        super().__init__()
        self.current = current
        self.latest = latest

    def compose(self) -> ComposeResult:
        with Container(id="resume-page"):
            yield Static("A NEW VERSION IS READY", id="update-mark")
            yield Static("Symphony found a newer release", id="resume-title")
            yield Static(
                f"Installed {self.current}   ·   Latest {self.latest}",
                id="resume-subtitle",
            )
            yield OptionList(
                Option(Group(
                    Text("›  Update now", no_wrap=True),
                    Text("   Install the latest symphony-code and restart", style=SYMPHONY_COLORS["muted"]),
                ), id="yes"),
                Option(Group(
                    Text("›  Not now", no_wrap=True),
                    Text("   Keep this version and open Symphony", style=SYMPHONY_COLORS["muted"]),
                ), id="no"),
                id="resume-list",
            )
            yield Static("↑↓ select   Enter confirm   Esc not now", id="resume-hint")

    def on_mount(self) -> None:
        self.console.push_theme(SYMPHONY_RICH_THEME, inherit=True)
        self.query_one("#resume-list", OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.exit(event.option_id == "yes")

    def action_decline(self) -> None:
        self.exit(False)


def ask_to_update(current: str, latest: str) -> bool:
    """Show the update screen. False keeps the installed version."""
    return bool(UpdateApp(current, latest).run())
