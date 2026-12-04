"""One run's process block: thinking, reasoning, tool groups, and the Markdown they render with."""
from __future__ import annotations

import random
import time
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any, Mapping, Optional

from rich.console import RenderableType
from rich.style import Style
from rich.text import Text
from textual import events
from textual.containers import Container, Horizontal, VerticalScroll
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Collapsible, Static

from coding_agent.tui.tool_views import ToolOutcome
from coding_agent.tui.transcript import (
    ArtifactRow,
    AssistantMessage,
    Notice,
    RunSummary,
    SelectableStatic,
    TranscriptScroll,
    UserMessage,
    return_composer_focus,
)
from coding_agent.tui.welcome import Welcome

if TYPE_CHECKING:
    from coding_agent.tools.bash import Stream
from coding_agent.tui.tool_views import ToolCallSnapshot, ToolCallSummary, ToolCallWidget


class ThinkingStatus(Static):
    """Muted run/usage metadata displayed directly beneath the user prompt."""

    # Short, present-participle activity verbs in the style of Claude Code's
    # spinner words. These rotate while a model turn is in flight.
    _CHURNING_VERBS = (
        "Thinking",
        "Cooking",
        "Noodling",
        "Pondering",
        "Wandering",
        "Tinkering",
        "Musing",
        "Orbiting",
        "Whisking",
        "Grooving",
        "Spelunking",
        "Percolating",
        "Ruminating",
        "Concocting",
        "Meandering",
        "Incubating",
        "Harmonizing",
        "Forging",
        "Sketching",
        "Vibing",
        "Stargazing",
        "Brewing",
        "Marinating",
        "Gallivanting",
        "Pontificating",
        "Combobulating",
        "Enchanting",
        "Moonwalking",
        "Reticulating",
        "Wrangling",
    )

    _WORKING_COLORS = (
        "#6f5930",
        "#94733a",
        "#bd9145",
        "#e2b85f",
        "#f0d58a",
        "#d7a84b",
        "#a77f3d",
    )

    def __init__(self, text: str = "Thinking…") -> None:
        self._working = False
        self._churning = False
        self._working_detail = ""
        self._gradient_step = 0
        self._churning_started_at = 0.0
        self._churning_verb = "Thinking"
        self._animation_timer: Any = None
        super().__init__(classes="thinking-status")
        self.set_text(text)

    def on_mount(self) -> None:
        self._animation_timer = self.set_interval(0.12, self._advance_gradient)
        self._sync_animation_timer()

    def on_unmount(self) -> None:
        if self._animation_timer is not None:
            self._animation_timer.stop()
            self._animation_timer = None

    def watch_display(self, display: bool) -> None:
        del display
        self._sync_animation_timer()

    def set_visible(self, visible: bool) -> None:
        """Show or hide the status line and pause the gradient when it is off-screen."""
        self.display = visible
        self._sync_animation_timer()

    def _sync_animation_timer(self) -> None:
        timer = self._animation_timer
        if timer is None:
            return
        if self._working and self.display:
            timer.resume()
        else:
            timer.pause()

    def set_text(self, value: str) -> None:
        self._churning = False
        self._working = False
        self._sync_animation_timer()
        self.update(Text(f"✻  {value}", style="#666666"))

    def set_churning(self) -> None:
        """Show the normal waiting state for a model turn."""
        self._churning = True
        self._working = True
        self._working_detail = ""
        self._churning_started_at = time.monotonic()
        self._churning_verb = random.choice(self._CHURNING_VERBS)
        self._sync_animation_timer()
        self._render_churning()

    def _render_churning(self) -> None:
        elapsed = time.monotonic() - self._churning_started_at
        self.update(Text(f"{self._churning_verb} {elapsed:.1f}s", style="#858585"))

    def set_working(self, detail: str = "") -> None:
        """Show a moving color gradient while a model request is retrying."""
        self._churning = False
        self._working = True
        self._working_detail = detail
        self._sync_animation_timer()
        self._render_working()

    def _advance_gradient(self) -> None:
        if not self._working or not self.display:
            self._sync_animation_timer()
            return
        if self._churning:
            self._render_churning()
            return
        self._gradient_step = (self._gradient_step + 1) % len(self._WORKING_COLORS)
        # Only colors changed; preserve geometry and Textual's scroll fast path.
        self._render_working(layout=False)

    def _render_working(self, *, layout: bool = True) -> None:
        label = "✻  Working"
        line = Text()
        for index, character in enumerate(label):
            color = self._WORKING_COLORS[
                (index + self._gradient_step) % len(self._WORKING_COLORS)
            ]
            line.append(character, style=f"bold {color}")
        if self._working_detail:
            line.append(f"  ·  {self._working_detail}", style="#666666")
        self.update(line, layout=layout)


class RunFold(Static, can_focus=True):
    """Hides the older rows of a long run of tool calls behind one header.

    Grok Build calls this group truncation: once a dense run passes
    ``kinds.VISIBLE_ROWS`` rows, the oldest rows fold behind a header that
    counts what they did, "Edited 8 files, Ran 3 commands", and the newest
    rows stay visible. A click or Enter shows or hides the folded rows.
    """

    def __init__(self) -> None:
        self.hidden: list[Widget] = []
        self.is_expanded = False
        super().__init__(classes="run-fold", markup=False)

    def set_hidden(self, items: list[Widget]) -> None:
        self.hidden = items
        self._apply()

    def toggle(self) -> None:
        self.is_expanded = not self.is_expanded
        self._apply()

    def release(self) -> None:
        """Show every row again, as when the run folds into its summary."""
        for item in self.hidden:
            item.display = True
        self.hidden = []

    def _apply(self) -> None:
        for item in self.hidden:
            item.display = self.is_expanded
        self.refresh(layout=True)

    def render(self) -> Text:
        from coding_agent.tui.tool_views import ToolCallSummary, ToolCallWidget

        # Like a group header, the fold does not list what it hides: opening it
        # shows the rows. It says how many steps are folded and whether any failed.
        steps = failed = 0
        for item in self.hidden:
            if isinstance(item, ToolCallSummary):
                steps += item.count
                failed += sum(call.status == "failed" for call in item.calls)
            elif isinstance(item, ToolCallWidget):
                steps += 1
                failed += item.status == "failed"
        text = Text()
        if self.is_expanded:
            text.append(f"Hide {steps} earlier {'step' if steps == 1 else 'steps'}", style="bold #8ab4cf")
        else:
            text.append(f"{steps} earlier {'step' if steps == 1 else 'steps'}", style="bold #8ab4cf")
        if failed:
            text.append(f" · {failed} failed", style="bold #d66b73")
        if not self.is_expanded:
            text.append("  show", style="#5f6b75")
        return text

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.toggle()

    def on_key(self, event: events.Key) -> None:
        if event.key in {"enter", "space"}:
            event.stop()
            event.prevent_default()
            self.toggle()


@dataclass(frozen=True)
class TimelineEntry:
    """Shared identity and display state for one timeline row."""

    entry_id: int
    kind: str
    widget: Widget
    expanded: bool = False


class RunProcess(Container):
    """One run's flat timeline of live status, thoughts, and tools."""

    def __init__(self, thinking: ThinkingStatus) -> None:
        # ``_items`` is the single source of truth for timeline order. Items
        # added before this container is composed are yielded by ``compose``;
        # items added afterwards are mounted directly. ``entries`` mirrors
        # that order with stable ids so later virtualization can render the
        # same state without asking each widget to own it.
        self._next_entry_id = 1
        self.entries: list[TimelineEntry] = []
        self._items: list[Widget] = [thinking]
        self._remember_entry(thinking)
        self._thinking = thinking
        self._completed = False
        self.completed_summary = None
        # The current dense run of tool rows (cards and groups) and the header
        # that folds its older rows once it outgrows ``VISIBLE_ROWS``.
        self._stretch: list[Widget] = []
        self._fold: RunFold | None = None
        super().__init__(classes="run-process")

    def compose(self):  # type: ignore[no-untyped-def]
        yield from self._items

    def on_mount(self) -> None:
        """Mount items queued during composition."""
        pending = [item for item in self._items if item.parent is None]
        if pending:
            self.mount(*pending)

    def _remember_entry(self, widget: Widget) -> None:
        from coding_agent.tui.tool_views import ToolCallSummary

        expanded = isinstance(widget, ToolCallSummary) and widget.is_expanded
        self.entries.append(TimelineEntry(self._next_entry_id, type(widget).__name__, widget, expanded))
        self._next_entry_id += 1

    def add_item(self, widget: Widget) -> None:
        # A card is placed on every update until its mount completes (callers
        # check ``is_attached``, which turns true only then). Place it once.
        if widget in self._items:
            return
        self._items.append(widget)
        self._remember_entry(widget)
        if self.is_mounted:
            # Composing the card moves its header into place, and each move
            # asks for a layout. Hold repaints until the row is complete so
            # the screen lays out once.
            with self.app.batch_update():
                self.mount(widget)
                self._track_stretch(widget)
        else:
            self._track_stretch(widget)

    def _track_stretch(self, widget: Widget) -> None:
        """Extend the dense run with a tool row, or end it with anything else."""
        from coding_agent.tui.tool_views import CompletedRunSummary, ToolCallSummary, ToolCallWidget
        from coding_agent.tui.tools import VISIBLE_ROWS

        is_row = isinstance(widget, ToolCallWidget) or (
            isinstance(widget, ToolCallSummary) and not isinstance(widget, CompletedRunSummary)
        )
        if not is_row:
            if widget is not self._thinking:
                self._stretch = []
                self._fold = None
            return
        self._stretch.append(widget)
        overflow = len(self._stretch) - VISIBLE_ROWS
        if overflow <= 0:
            return
        if self._fold is None:
            self._fold = RunFold()
            self._insert_before(self._fold, self._stretch[0])
        self._fold.set_hidden(self._stretch[:overflow])

    def _insert_before(self, widget: Widget, anchor: Widget) -> None:
        index = self._items.index(anchor)
        self._items.insert(index, widget)
        position = next(i for i, entry in enumerate(self.entries) if entry.widget is anchor)
        self.entries.insert(position, TimelineEntry(self._next_entry_id, type(widget).__name__, widget))
        self._next_entry_id += 1
        if anchor.is_attached:
            self.mount(widget, before=anchor)

    def place_thinking_last(self) -> None:
        """Keep the live status below the work it is describing, without remounting it."""
        if not self._items or self._items[-1] is self._thinking:
            return
        self._items.remove(self._thinking)
        entry = next(item for item in self.entries if item.widget is self._thinking)
        self.entries.remove(entry)
        previous = self._items[-1]
        self._items.append(self._thinking)
        self.entries.append(entry)
        if self._thinking.is_attached and previous.is_attached:
            self.move_child(self._thinking, after=previous)

    def timeline_items(self) -> list[Widget]:
        """Timeline order, including items not yet flushed to the DOM."""
        return list(self._items)

    @property
    def completed(self) -> bool:
        return self._completed

    def complete(
        self, title: str, *, collapse: bool = False, verb: str = "", duration: str = ""
    ) -> None:
        """Finalize the run, optionally collecting its work before the final reply."""
        if self._completed:
            return
        self._completed = True
        self._thinking.set_visible(False)
        if collapse:
            self.fold_into_summary(verb=verb, duration=duration)
        self.add_item(ProcessComplete(title))

    def fold_into_summary(self, *, verb: str = "", duration: str = "") -> None:
        """Collect tool/thought snapshots, including finished action cards.

        Subagents, generated images and background jobs stay: each is still
        something to open or watch after the reply.
        """
        from coding_agent.tui.subagents import SubagentWidget
        from coding_agent.tui.tool_views import (
            BashToolWidget,
            CompletedRunSummary,
            GenerateImageWidget,
            ThoughtSnapshot,
            ToolCallSummary,
            ToolCallWidget,
        )
        from coding_agent.tui.transcript import AssistantMessage

        snapshots = []
        assistants = [item for item in self._items if isinstance(item, AssistantMessage)]
        final_assistant = assistants[-1] if assistants else None
        removed: list[Widget] = []
        for fold in [item for item in self._items if isinstance(item, RunFold)]:
            fold.release()
        self._stretch = []
        self._fold = None
        for item in self._items:
            if isinstance(item, ReasoningWidget):
                snapshots.append(ThoughtSnapshot(item.title, item.reasoning_text))
            elif isinstance(item, ToolCallSummary):
                snapshots.extend(item.entries)
            elif isinstance(item, ToolCallWidget) and not (
                isinstance(item, (SubagentWidget, GenerateImageWidget))
                or isinstance(item, BashToolWidget) and item.arguments.get("background")
            ):
                snapshots.append(item.snapshot())
            elif isinstance(item, RunFold):
                pass
            elif not (isinstance(item, AssistantMessage) and item is not final_assistant):
                continue
            removed.append(item)
        summary = CompletedRunSummary(snapshots, verb=verb, duration=duration)
        self.completed_summary = summary
        removed_set = set(removed)
        self._items = [item for item in self._items if item not in removed_set]
        self.entries = [entry for entry in self.entries if entry.widget not in removed_set]
        for item in removed:
            if item.is_attached:
                item.remove()
        if not summary.entries:
            return
        if final_assistant is not None:
            index = self._items.index(final_assistant)
            self._items.insert(index, summary)
            self.entries.insert(
                index,
                TimelineEntry(self._next_entry_id, type(summary).__name__, summary, summary.is_expanded),
            )
            self._next_entry_id += 1
            if final_assistant.is_attached:
                self.mount(summary, before=final_assistant)
        else:
            self.add_item(summary)

    def absorb_late_call(self, snapshot: Any) -> None:
        """Keep a tool result that arrives after folding inside the run summary."""
        summary = self.completed_summary
        if summary is None or snapshot.call_id in summary.call_ids:
            return
        summary.add_call(snapshot)

    def archive_text(self) -> str:
        from coding_agent.tui.tool_views import ToolCallSummary, ToolCallWidget

        chunks: list[str] = []
        for item in self.timeline_items():
            if isinstance(item, ThinkingStatus):
                continue
            if isinstance(item, ReasoningWidget):
                if item.reasoning_text:
                    chunks.append(f"THOUGHT\n{item.reasoning_text}")
            elif isinstance(item, ToolCallWidget):
                chunks.append(item.snapshot().as_text())
            elif isinstance(item, ToolCallSummary):
                chunks.append(item.archive_text())
            elif isinstance(item, (AssistantMessage, UserMessage, Notice, RunSummary, ArtifactRow)):
                chunks.append(item.archive_text())
        return "\n\n".join(chunk for chunk in chunks if chunk)


class ProcessComplete(Static):
    """Compact completion row for a finished run."""

    def __init__(self, title: str) -> None:
        super().__init__(
            Text(f"✓  {title}", style="#858585"), classes="process-complete"
        )


class ReasoningHeader(Horizontal, can_focus=True):
    """Focusable Thought header that matches the compact tool-call line."""

    class Toggle(Message):
        pass

    def _on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Toggle())
        self.app.call_after_refresh(return_composer_focus, self)

    def _on_key(self, event: events.Key) -> None:
        if event.key in {"enter", "space"}:
            event.stop()
            self.post_message(self.Toggle())


REASONING_CODE = "reasoning-text--code"


class ReasoningBody(SelectableStatic):
    """Thinking text rendered as markdown in the muted thinking tone.

    Each chunk swaps the source and re-renders this same widget; nothing is
    remounted. While streaming, completed top-level blocks stay frozen and only
    the unfinished tail is parsed again. A completed thought renders once.
    """

    COMPONENT_CLASSES = {REASONING_CODE}

    def __init__(self) -> None:
        # markdown-it loads with the first reasoning block, not the first paint.
        from coding_agent.tui.thinking import StreamingThinkingRenderer

        self._source = ""
        self._streaming = True
        self._renderer = StreamingThinkingRenderer()
        self._rendered: tuple[str, bool, Style, RenderableType] | None = None
        super().__init__(classes="reasoning-text", markup=False)

    def show_markdown(self, source: str, *, streaming: bool) -> None:
        if (source, streaming) == (self._source, self._streaming):
            return
        self._source = source
        self._streaming = streaming
        # render() reads the source just stored and returns the cached
        # markdown. The fitted update relayouts only when that grew a line.
        self._update_fitted(self.render())

    def render(self) -> RenderableType:
        code_style = self.get_component_rich_style(REASONING_CODE, partial=True, default=Style())
        key = (self._source, self._streaming, code_style)
        if self._rendered is None or self._rendered[:3] != key:
            if self._streaming:
                renderable = self._renderer.render(self._source or " ", code_style=code_style)
            else:
                from coding_agent.tui.thinking import render_thinking

                renderable = render_thinking(self._source or " ", code_style=code_style, streaming=False)
            self._rendered = (*key, renderable)
        return self._rendered[3]


class ReasoningScroll(VerticalScroll):
    """A thought's capped body. The wheel scrolls the transcript, not this box.

    A nested scroll area under the pointer takes every wheel tick until it
    reaches its own end. A live thought follows its newest text, so it never
    gets there, and the transcript looks frozen while the run streams.
    Declining the pointer scroll lets the event bubble to ``#transcript``.
    """

    def _scroll_down_for_pointer(self, **_: Any) -> bool:
        return False

    def _scroll_up_for_pointer(self, **_: Any) -> bool:
        return False


class ReasoningWidget(Collapsible):
    """A live thought whose inner scroll area is anchored to its newest text."""

    def __init__(self, content: str = "", *, started_at: float | None = None) -> None:
        # Collapsible's constructor can invoke the collapsed watcher before
        # set_content(), so initialize the deferred body state first.
        self._body_source = ""
        self._body_streaming = True
        self._body = ReasoningBody()
        self._scroll = ReasoningScroll(self._body, classes="reasoning-scroll")
        self._label = Static("Thinking…", classes="reasoning-label", markup=False)
        self._status = Static("", classes="reasoning-status", markup=False)
        # A provider may send a whole thought at once after thinking silently,
        # so the clock starts where the model began (turn start or the previous
        # thought), not when the text first paints.
        self._started_at = monotonic() if started_at is None else started_at
        self.last_update = self._started_at
        self._duration: float | None = None
        super().__init__(
            title="Thinking…",
            collapsed=False,
            collapsed_symbol="",
            expanded_symbol="",
            classes="reasoning-block is-live",
        )
        self.set_content(content)

    def compose(self):  # type: ignore[no-untyped-def]
        # The visible header is the timeline line. CollapsibleTitle is zero
        # height and rewrites its label on mount, which asks for a layout.
        with ReasoningHeader(classes="reasoning-header"):
            yield self._label
            yield self._status
        with self.Contents():
            yield self._scroll

    def on_reasoning_header_toggle(self, event: ReasoningHeader.Toggle) -> None:
        event.stop()
        self.collapsed = not self.collapsed

    def _watch_collapsed(self, collapsed: bool) -> None:
        if not collapsed:
            self._sync_body()
        self._update_collapsed(collapsed)
        if collapsed:
            self.post_message(self.Collapsed(self))
        else:
            self.post_message(self.Expanded(self))
        self._scroll.display = not collapsed

    def _set_visible_title(self, title: str) -> None:
        self.title = title
        label, _, duration = title.partition(" ")
        self._label.update(label or "Thought")
        self._status.update(duration)

    def set_content(self, content: str) -> None:
        self.last_update = monotonic()
        self.reasoning_text = content
        self._body_source = content
        self._body_streaming = True
        if not self.collapsed:
            self._sync_body()

    def _sync_body(self) -> None:
        """Apply the latest source only when the thought is visible."""
        self._body.show_markdown(self._body_source, streaming=self._body_streaming)

    def on_mount(self) -> None:
        # Anchored, the inner area follows new text until the reader scrolls it.
        self._scroll.anchor()

    @staticmethod
    def _format_duration(seconds: float) -> str:
        if seconds < 10:
            return f"{seconds:.1f}s"
        if seconds < 60:
            return f"{seconds:.0f}s"
        minutes, remainder = divmod(int(seconds), 60)
        return f"{minutes}m {remainder:02d}s"

    def complete(self) -> None:
        if self.has_class("is-complete"):
            return
        if self.is_mounted:
            self._scroll.anchor(False)
            self._scroll.scroll_home(animate=False, force=True)
        # End at the last text, not at whatever event closes the thought.
        self._duration = max(0.0, self.last_update - self._started_at)
        completed_title = f"Thought {self._format_duration(self._duration)}"
        self._body_source = self.reasoning_text.strip()
        self._body_streaming = False
        # Keep completed reasoning expanded so the provider's streamed content
        # remains visible; the title still identifies the Thought row.
        if self.collapsed:
            self.collapsed = False  # The watcher flushes the final body state.
        else:
            self._sync_body()
        self._set_visible_title(completed_title)
        self.remove_class("is-live")
        self.add_class("is-complete")


class TranscriptSurface:
    """TranscriptView implementation mixed into CodingAgentApp."""

    # Where the next thought's clock starts: the model turn, or the last thought.
    _thought_since: float | None = None

    def _mount_transcript(self, widget: Widget) -> None:
        self.query_one("#transcript", TranscriptScroll).add_row(widget)

    def finalize_transcript_history(self) -> None:
        """Freeze completed message renders after restoring history."""
        for message in self.query(".message"):
            if isinstance(message, SelectableStatic):
                message.freeze_render()

    def set_assistant(self, text: str, *, new: bool = False) -> None:
        if new or self._assistant is None:
            if self._thinking is not None:
                self._thinking.set_visible(False)
            self._assistant = AssistantMessage(text, streaming=True)
            # Keep assistant text in the run timeline so tools and text stay in
            # stream order: a later non-tool widget can close the open stretch.
            if self._process is not None and not self._process.completed:
                self._mount_process_item(self._assistant)
            else:
                self._mount_transcript(self._assistant)
        else:
            self._assistant.set_content(text, streaming=True)

    def finish_assistant(self) -> None:
        if self._assistant is not None:
            self._assistant.finish_stream()

    def invalidate_workspace_caches(self) -> None:
        self._file_index.invalidate()

    def set_thinking(self, text: str) -> None:
        if self._thinking is None:
            self._thinking = ThinkingStatus(text)
            self._process = RunProcess(self._thinking)
            self._mount_transcript(self._process)
        else:
            self._thinking.set_text(text)

    def set_working(self, detail: str = "") -> None:
        if self._thinking is None:
            self.set_thinking("Working")
        assert self._thinking is not None
        self._thinking.set_visible(True)
        self._thinking.set_working(detail)

    def set_churning(self, turn: int = 0) -> None:
        if self._thinking is None:
            self.set_thinking("Churning")
        assert self._thinking is not None
        self._thinking.set_visible(True)
        self._thinking.set_churning()
        self._thought_since = monotonic()
        if self._process is not None:
            self._process.place_thinking_last()

    def _mount_process_item(self, widget: Widget) -> None:
        """Append a run timeline entry; anything but a tool row ends the open group."""
        if self._process is None:
            self.set_thinking("Thinking…")
        assert self._process is not None
        self._close_tool_group()
        self._process.add_item(widget)

    def _close_tool_group(self) -> None:
        if self._open_tool_group is not None:
            self._open_tool_group.close()
            self._open_tool_group = None

    def set_reasoning(self, text: str, *, new: bool = False) -> None:
        if new or self._reasoning is None:
            if self._thinking is not None:
                self._thinking.set_visible(False)
            self._reasoning = ReasoningWidget(text, started_at=self._thought_since)
            self._mount_process_item(self._reasoning)
        else:
            self._reasoning.set_content(text)

    def finish_reasoning(self) -> None:
        if self._reasoning is None:
            return
        self._reasoning.complete()
        self._thought_since = self._reasoning.last_update
        self._reasoning = None

    def add_tool(self, call_id: str, name: str) -> None:
        self._show_tool(self._new_tool(call_id, name))

    def _new_tool(self, call_id: str, name: str) -> ToolCallWidget:
        from coding_agent.tui.tool_views import make_tool_widget

        if self._thinking is not None:
            self._thinking.set_visible(False)
        tool = make_tool_widget(call_id, name, workspace=self.workspace)
        self._tools[call_id] = tool
        return tool

    def _show_tool(self, tool: ToolCallWidget) -> None:
        """Mount an action's card once, or place/update an exploring call in its group."""
        if tool.keep_in_transcript and not (
            self._process is not None and self._process.completed and tool.status in {"done", "failed"}
        ):
            # A restored card may still wait in a spacer: show it in its place.
            if not tool.is_attached and not self.query_one("#transcript", TranscriptScroll).unpark(tool):
                self._mount_process_item(tool)
            return
        snapshot = tool.snapshot()
        if self._process is not None and self._process.completed:
            self._process.absorb_late_call(snapshot)
            self._tool_groups[tool.call_id] = self._process.completed_summary or self._tool_groups.get(tool.call_id)
            return
        group = self._tool_groups.get(tool.call_id)
        if group is not None:
            group.update_call(snapshot)
            return
        group = self._tool_group_for(snapshot)
        group.add_call(snapshot)
        self._tool_groups[tool.call_id] = group

    def _tool_group_for(self, snapshot: ToolCallSnapshot) -> ToolCallSummary:
        from coding_agent.tui.tool_views import ToolCallSummary

        group = self._open_tool_group
        if group is not None and group.accepts(snapshot):
            return group
        # Folded from the start, like Grok Build: the counted header says what
        # the run is doing; a click opens the rows.
        group = ToolCallSummary(expanded=False)
        self._mount_process_item(group)
        self._open_tool_group = group
        return group

    def update_tool(
        self,
        call_id: str,
        *,
        tool_name: str = "tool",
        arguments: Optional[Mapping[str, Any]] = None,
        raw_arguments: str = "",
        status: str = "preparing",
        result: Any = None,
        outcome: "ToolOutcome | None" = None,
    ) -> None:
        tool = self._tools.get(call_id)
        if tool is None:
            if call_id in self._tool_groups:
                return  # a finished group row is final; its model is released
            tool = self._new_tool(call_id, tool_name)
        if status == "running":
            tool.set_running(arguments)
        elif status in {"done", "failed"}:
            tool.set_result(result, outcome)
            if status == "failed":
                tool.status = "failed"
                tool.refresh_content()
            if tool.tool_name in {"write_file", "patch", "bash"}:
                self.invalidate_workspace_caches()
        else:
            tool.set_arguments(arguments, raw_arguments)
        self._show_tool(tool)
        if not tool.keep_in_transcript and status in {"done", "failed"}:
            # The group row holds the finished call's snapshot. Dropping the
            # unmounted model keeps a session from retaining a widget tree
            # per finished call (and the GC work that comes with it).
            del self._tools[call_id]

    def append_tool_output(self, call_id: str, chunk: str, stream: "Stream" = "stdout") -> None:
        """Feed a streamed output chunk to its Bash card, in place."""
        from coding_agent.tui.tool_views import BashToolWidget

        tool = self._tools.get(call_id)
        if isinstance(tool, BashToolWidget):
            tool.append_output(chunk, stream)

    def add_notice(self, text: str, tone: str = "info") -> None:
        notice = Notice(text, tone)
        if self._busy and self._process is not None:
            self._mount_process_item(notice)
        else:
            self._mount_transcript(notice)

    def remove_artifact(self, identifier: str) -> None:
        from coding_agent.tui.chrome import TopBar

        self._session_artifacts = {key: value for key, value in self._session_artifacts.items() if key.name != identifier}
        self.query_one("#topbar", TopBar).set_artifact_count(len(self._session_artifacts))

    def add_artifact(self, title: str, detail: str, path: Path) -> None:
        from coding_agent.tui.chrome import TopBar, artifact_key

        self._session_artifacts[artifact_key(path)] = (title, detail, path)

        self.query_one("#topbar", TopBar).set_artifact_count(len(self._session_artifacts))

    def add_run_summary(
        self,
        summary: str,
        *,
        label: str = "summary so far",
        event_type: str = "run_summary",
    ) -> None:
        widget = RunSummary(summary, label=label, event_type=event_type)
        if self._busy and self._process is not None:
            self._mount_process_item(widget)
        else:
            self._mount_transcript(widget)

    def finish_process(
        self, title: str, *, collapse: bool = True, verb: str = "", duration: str = ""
    ) -> None:
        """Collect successful run work and retain the final reply and metrics."""
        self._close_tool_group()
        if self._process is not None:
            self._process.complete(title, collapse=collapse, verb=verb, duration=duration)
            summary = self._process.completed_summary
            if summary is not None:
                retained = set(self._process.timeline_items())
                for call_id in summary.call_ids:
                    # Old grouped widgets have also been folded away. Point
                    # their IDs at the surviving summary rather than retaining
                    # the detached groups for the rest of the session.
                    self._tool_groups[call_id] = summary
                    tool = self._tools.get(call_id)
                    if tool is not None and tool not in retained and tool.status in {"done", "failed"}:
                        del self._tools[call_id]

    def mount_transcript(self, widget: Widget) -> None:
        """Public adapter used by the persisted-history loader."""
        self._mount_transcript(widget)

    def mount_transcript_batch(self, widgets: list[Widget]) -> None:
        """Mount restored history in one layout pass instead of one per row."""
        self.prepend_transcript_batch(widgets)

    def prepend_transcript_batch(self, widgets: list[Widget]) -> None:
        """Insert older history above what is already visible, preserving scroll."""
        if not widgets:
            return
        self.query_one("#transcript", TranscriptScroll).prepend_rows(widgets)

    def action_copy_selection(self) -> None:
        """Copy the currently selected rendered transcript text to the clipboard."""
        selected = self.screen.get_selected_text()
        if selected:
            self.app.copy_to_clipboard(selected)

    def on_mouse_up(self, event: events.MouseUp) -> None:
        """Copy the drag selection, then clear its highlight."""
        if self.screen.get_selected_text():
            self.action_copy_selection()
            self.app.notify("Copied to clipboard!")
            self.screen.clear_selection()

    def action_clear_transcript(self) -> None:
        transcript = self.query_one("#transcript", TranscriptScroll)
        transcript.clear_rows()
        transcript.show_welcome(Welcome(self.workspace))
        self._assistant = None
        self._thinking = None
        self._reasoning = None
        self._process = None
        self._tools.clear()
        self._tool_groups.clear()
        self._open_tool_group = None
