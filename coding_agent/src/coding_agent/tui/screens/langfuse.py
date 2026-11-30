"""Small in-session setup form for Langfuse credentials."""

from __future__ import annotations

import os

from textual.app import ComposeResult
from textual.containers import Container
from textual.widgets import Input, Static

from coding_agent.config.credentials import global_env_path, upsert_dotenv
from coding_agent.tui.screens.modal import ModalBase, ModalCloseButton


class LangfuseSetupScreen(ModalBase[bool]):
    """Collect Langfuse credentials without displaying the secret key."""

    # Match the provider onboarding modal: a full-size, dark modal pane with
    # the same header, input, error, and footer treatment.
    CSS = """
    LangfuseSetupScreen {
        align: center middle;
        background: rgba(0, 0, 0, 0.52);
    }

    #langfuse-pane {
        width: 98%;
        max-width: 180;
        height: 94%;
        padding: 0 1;
        background: $palette-background;
        border: round $palette-edge;
    }

    #langfuse-pane > #modal-close {
        background: $palette-background;
    }

    #langfuse-title {
        width: 100%;
        height: 3;
        min-height: 3;
        padding: 1 8 0 1;
        color: $palette-foreground;
        text-style: bold;
        background: $palette-background;
        border-bottom: solid $palette-edge;
    }

    #langfuse-subtitle {
        width: 100%;
        height: 2;
        padding: 1 1 0 1;
        color: $palette-muted;
        background: $palette-background;
    }

    #langfuse-pane Input {
        width: 100%;
        height: 3;
        margin: 1 1 0 1;
        background: $palette-surface;
        color: $palette-foreground;
        border: tall $palette-edge;
    }

    #langfuse-pane Input:focus {
        border: tall $palette-type;
    }

    #langfuse-error {
        height: 1;
        margin: 1 1 0 1;
        color: $palette-keyword;
    }

    #langfuse-hint {
        width: 100%;
        height: 2;
        padding: 1 1 0 1;
        color: $palette-muted-dim;
        background: $palette-background;
        border-top: solid $palette-edge;
    }
    """

    def compose(self) -> ComposeResult:
        with Container(id="langfuse-pane", classes="modal-pane"):
            yield ModalCloseButton("Esc", id="modal-close")
            yield Static("Langfuse setup", id="langfuse-title")
            yield Static(
                "Send run traces to Langfuse. Keys are saved to ~/.symphony/.env (0600).",
                id="langfuse-subtitle",
            )
            yield Input(
                value=os.environ.get("LANGFUSE_PUBLIC_KEY", ""),
                placeholder="pk-lf-...",
                id="langfuse-public-key",
            )
            yield Input(
                placeholder="sk-lf-...",
                password=True,
                id="langfuse-secret-key",
            )
            yield Input(
                value=os.environ.get("LANGFUSE_BASE_URL", "https://cloud.langfuse.com"),
                placeholder="https://cloud.langfuse.com",
                id="langfuse-base-url",
            )
            yield Static("Enter submits · Esc cancels", id="langfuse-hint")
            yield Static("", id="langfuse-error")

    def on_mount(self) -> None:
        self.query_one("#langfuse-public-key", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "langfuse-public-key":
            self.query_one("#langfuse-secret-key", Input).focus()
            return
        if event.input.id == "langfuse-secret-key":
            self.query_one("#langfuse-base-url", Input).focus()
            return
        public_key = self.query_one("#langfuse-public-key", Input).value.strip()
        secret_key = self.query_one("#langfuse-secret-key", Input).value.strip()
        base_url = self.query_one("#langfuse-base-url", Input).value.strip()
        if not public_key or not secret_key:
            self.query_one("#langfuse-error", Static).update(
                "Public and secret keys are required."
            )
            return
        updates = {
            "LANGFUSE_PUBLIC_KEY": public_key,
            "LANGFUSE_SECRET_KEY": secret_key,
        }
        if base_url:
            updates["LANGFUSE_BASE_URL"] = base_url
        upsert_dotenv(global_env_path(), updates)
        os.environ.update(updates)
        self.dismiss(True)


__all__ = ["LangfuseSetupScreen"]
