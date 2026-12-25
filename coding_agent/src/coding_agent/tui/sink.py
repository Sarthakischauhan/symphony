"""The Textual event sink: harness events become app messages, questions wait for the composer.

Loaded with the agent, not at first paint, because it subclasses core_harness types.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from coding_agent.tui.events import HarnessEvent
from coding_agent.widget_fields import EventFields
from core_harness import EventSink, HumanInteraction


class TextualInteraction(HumanInteraction):
    """The TUI's question slot. An unbound sink has nobody to ask."""

    sink: "TextualEventSink"

    async def request_user_input(self, *, default: str = "", **question: Any) -> str:
        if self.sink._app is None:
            return default
        return await super().request_user_input(default=default, **question)


class TextualEventSink(EventSink):
    """TUI adapter: post events to the app and track the TUI's cancel state."""

    interaction: TextualInteraction

    def __init__(self, *, workspace: str | Path = ".") -> None:
        super().__init__()
        self._app: Any = None
        self.workspace = Path(workspace).resolve()
        self.interaction = TextualInteraction(self)
        self._cancelled = False
        self._cancel_reason = "cancelled"
        self._cancel_parent: Optional[TextualEventSink] = None
        self._returned_inputs: list[str] = []
        # Widget fields shared with stdio; forks share one instance.
        self.fields = EventFields()

    def bind(self, app: Any) -> None:
        self._app = app

    def fork(self) -> "TextualEventSink":
        """Child plane with the shared composer.

        The TUI has one pending-question slot and answers on the parent plane,
        so the child's interaction port is a fork of this one.
        """
        child = TextualEventSink(workspace=self.workspace)
        child.bind(self._app)
        child._cancel_parent = self
        child.fields = self.fields
        child.interaction = self.interaction.fork(child)
        return child

    async def deliver(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self._app is None:
            return
        # Register the waiter before posting the message.  The Textual event
        # may be handled immediately, while AskUserTool only calls
        # ``ask_user`` after ``emit`` returns.
        if event_type == "question_asked":
            request_id = str(payload.get("request_id") or "")
            if request_id:
                self.interaction.expect(request_id)
        if event_type == "user_input_returned":
            self._returned_inputs.append(str(payload["inbox_id"]))
        for name, body in self.fields.apply(event_type, payload):
            self._app.post_message(HarnessEvent(name, body))

    def take_returned_inputs(self) -> list[str]:
        returned, self._returned_inputs = self._returned_inputs, []
        return returned

    def request_cancel(self, reason: str = "user_cancel") -> None:
        """Dismiss pending questions. The TUI cancels the run worker."""
        self._cancelled = True
        self._cancel_reason = reason
        self.interaction.dismiss("Deny")

    @property
    def cancelled(self) -> bool:
        if self._cancelled:
            return True
        parent = self._cancel_parent
        return bool(parent is not None and parent.cancelled)

    @property
    def cancel_reason(self) -> str:
        if self._cancelled:
            return self._cancel_reason
        parent = self._cancel_parent
        if parent is not None and parent.cancelled:
            return parent.cancel_reason
        return self._cancel_reason

    def reset_cancel(self) -> None:
        self._cancelled = False
        self._cancel_reason = "cancelled"
