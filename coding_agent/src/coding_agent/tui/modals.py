"""Modal screens: the shared modal base, questions, cost and usage, context, learning, extensions, artifacts and the theme picker."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from datetime import timezone
from pathlib import Path
from typing import Callable
import asyncio
import re

from core_ai.models.pricing import format_cost
from core_ai.providers.catalog import configured_provider_ids, get_provider
from core_ai.quota import QuotaResult, quota_service
from core_harness import ContextReport
from rich.console import Group
from rich.console import RenderableType
from rich.syntax import Syntax
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container
from textual.containers import Horizontal
from textual.containers import Vertical
from textual.widgets import OptionList, Static
from textual.widgets import TabbedContent, TabPane
from textual.widgets.option_list import Option

from coding_agent.addons.learning.store import LearningStore, Lesson
from coding_agent.addons.plugins.resolve import ResolvedPlugin
from coding_agent.addons.skills.args import render_args
from coding_agent.addons.skills.catalog import CatalogEntry, SkillCatalog
from coding_agent.extensions.diagnostics import Diagnostic
from coding_agent.tui.syntax import SYMPHONY_CODE_THEME
from coding_agent.tui.theme import SYMPHONY_COLORS
from coding_agent.tui.theme import CONTEXT_MODAL_CSS
from coding_agent.tui.theme import EXTENSIONS_MODAL_CSS
from coding_agent.tui.theme import LEARNING_MODAL_CSS
from coding_agent.tui.theme import ThemePalette
from coding_agent.tui.base import EmptyState, ModalBase, ModalCloseButton, ModalScroll




















class CostBreakdownScreen(ModalBase[None]):
    """One row per model, most expensive first, plus the session total."""

    CSS = """
    CostBreakdownScreen { align: center middle; background: rgba(0, 0, 0, 0.52); }
    #cost-pane {
        width: 64;
        height: auto;
        max-height: 80%;
        padding: 0 1 1 1;
        background: $palette-background;
        border: round $palette-edge;
    }
    #cost-title {
        height: 3;
        padding: 1 1 0 1;
        color: $palette-foreground;
        text-style: bold;
        background: $palette-background;
    }
    #cost-body { height: auto; padding: 0 1; background: $palette-background; color: $palette-foreground; }
    """

    def __init__(self, costs: dict[str, float], total: float | None = None) -> None:
        super().__init__()
        self._costs = dict(costs)
        self._total = sum(self._costs.values()) if total is None else total

    def compose(self) -> ComposeResult:
        with Container(id="cost-pane"):
            yield ModalCloseButton("esc", id="modal-close")
            yield Static("Session cost", id="cost-title")
            yield Static(self._body(), id="cost-body")

    def _body(self) -> str:
        rows = sorted(self._costs.items(), key=lambda item: item[1], reverse=True)
        width = max((len(name.split(":", 1)[-1]) for name, _ in rows), default=5)
        lines = [
            f"{name.split(':', 1)[-1]:<{width}}  {format_cost(amount)}"
            for name, amount in rows
            if amount > 0
        ]
        lines.append("")
        lines.append(f"{'total':<{width}}  {format_cost(self._total)}")
        return "\n".join(lines)


def _window_label(label: str) -> str:
    label = re.sub(r"^codex\s*·\s*", "", label, flags=re.IGNORECASE)
    label = re.sub(r"\b(?:five|5) hours?\b", "5 hours", label, flags=re.IGNORECASE)
    label = re.sub(r"\b(?:seven|7) days?\b", "7 days", label, flags=re.IGNORECASE)
    if label.startswith("7 days ") and " · " not in label:
        label = "7 days · " + label[len("7 days "):]
    return label


def _reset_label(reset: datetime, now: datetime) -> str:
    seconds = (reset - now).total_seconds()
    if seconds <= 0:
        return "reset time passed"
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size:
            count = int(seconds // size)
            return f"resets in {count} {unit}{'s' if count != 1 else ''}"
    return "resets in less than a minute"


class UsageScreen(ModalBase[None]):
    CSS = """
    UsageScreen { align: center middle; background: #000000 60%; }
    #usage-pane { width: 80%; max-width: 90; height: 75%; border: round $palette-panel-edge-focus; background: $palette-background; padding: 1 2; }
    #usage-title { height: 2; text-style: bold; }
    #usage-body { height: 1fr; }
    #usage-hint { height: 1; color: $palette-muted; }
    """
    BINDINGS = [*ModalBase.BINDINGS, Binding("r", "refresh_usage", "Refresh", show=False, priority=True)]

    def compose(self):
        with Container(id="usage-pane", classes="modal-pane"):
            yield ModalCloseButton("Esc", id="modal-close")
            yield Static("Provider usage", id="usage-title")
            with ModalScroll(id="usage-body"):
                yield Static("Loading provider usage…", id="usage-results", markup=False)
            yield Static("R refresh   ·   Esc close", id="usage-hint")

    def on_mount(self) -> None:
        self._load(False)

    def action_refresh_usage(self) -> None:
        self._load(True)

    def _load(self, refresh: bool) -> None:
        self.query_one("#usage-results", Static).update("Loading provider usage…")
        self.run_worker(self._fetch(refresh), group="usage", exclusive=True)

    async def _fetch(self, refresh: bool) -> None:
        providers = configured_provider_ids()
        results = await asyncio.gather(*(quota_service.get(provider, refresh=refresh) for provider in providers))
        if not self.is_mounted:
            return
        self.query_one("#usage-results", Static).update(self._format(results))

    @staticmethod
    def _format(results: list[QuotaResult]) -> Text:
        if not results:
            return Text("No providers configured. Use /login to add one.")
        text = Text()
        now = datetime.now(timezone.utc)
        for index, result in enumerate(results):
            if index:
                text.append("\n\n")
            text.append(get_provider(result.provider).label, style="bold")
            if result.message:
                text.append(f"\n  {result.message}", style=SYMPHONY_COLORS["muted"])
            for window in result.windows:
                label = _window_label(window.label)
                color = SYMPHONY_COLORS["accent"] if "5 hours" in label.lower() else SYMPHONY_COLORS["type"] if "7 days" in label.lower() or "weekly" in label.lower() else SYMPHONY_COLORS["attribute"]
                if any(item in label.lower() for item in ("hour", "day", "week", "other")):
                    filled = round(max(0, min(window.used_percent, 100)) * 22 / 100)
                    text.append(f"\n\n{label}\n")
                    text.append("█" * filled, style=color)
                    text.append("░" * (22 - filled), style=SYMPHONY_COLORS["panel_edge_focus"])
                    text.append(f"  {window.used_percent:g}% used")
                else:
                    text.append(f"\n{label}: ${window.used_percent:g}")
                if window.resets_at:
                    text.append(f" · {_reset_label(window.resets_at, now)}", style=SYMPHONY_COLORS["muted"])
        return text


_ROLE_TOKENS = {
    "system": "comment",
    "user": "attribute",
    "assistant": "type",
    "tool": "string",
    "skills": "accent",
    "schemas": "number",
}


class ContextModal(ModalBase[None]):
    """Estimated conversation usage and current extension inventory."""

    CSS = CONTEXT_MODAL_CSS

    def __init__(
        self,
        report: ContextReport,
        *,
        skills: tuple[str, ...] = (),
        skill_tokens: int = 0,
        plugins: tuple[str, ...] = (),
        tool_tokens: int = 0,
        tool_count: int = 0,
    ) -> None:
        super().__init__()
        self.report = report
        self.skills = skills
        self.skill_tokens = skill_tokens
        self.plugins = plugins
        self.tool_tokens = tool_tokens
        self.tool_count = tool_count

    def compose(self):  # type: ignore[no-untyped-def]
        with Container(id="context-pane", classes="modal-pane"):
            with Horizontal(id="context-header"):
                yield Static("Context", id="context-title")
                yield ModalCloseButton("Esc", id="modal-close")
            with ModalScroll(id="context-body", classes="modal-body"):
                yield Static(self._render_meters(), id="context-meters")

    def _render_meters(self) -> Text:
        system_tokens = next((bucket.tokens for bucket in self.report.buckets if bucket.role == "system"), 0)
        skill_tokens = min(self.skill_tokens, system_tokens)
        categories = [(bucket.role, bucket.label, bucket.tokens - skill_tokens if bucket.role == "system" else bucket.tokens)
                      for bucket in self.report.buckets]
        categories.extend((("skills", "Skills", skill_tokens), ("schemas", "Tool schemas", self.tool_tokens)))
        used = self.report.stored_tokens + self.tool_tokens
        limit = self.report.context_limit
        text = Text()
        text.append(f"~{used:,}", style="bold " + SYMPHONY_COLORS["foreground"])
        if limit:
            text.append(f" / {limit:,} tokens", style=SYMPHONY_COLORS["muted"])
            text.append(f"   ·   {used / limit * 100:.1f}%\n\n", style="bold " + SYMPHONY_COLORS["type"])
            boundaries: list[tuple[int, str]] = []
            total = 0
            for role, _label, tokens in categories:
                if tokens:
                    total += tokens
                    boundaries.append((min(100, round(total * 100 / limit)), role))
            for cell in range(100):
                role = next((role for boundary, role in boundaries if cell < boundary), None)
                text.append("■ " if role else "□ ", style=SYMPHONY_COLORS[_ROLE_TOKENS.get(role or "", "punctuation")])
                if cell % 10 == 9:
                    text.append("\n")
            text.append("\n")
        else:
            text.append(" tokens   ·   limit unknown\n\n", style=SYMPHONY_COLORS["muted"])
        for role, label, tokens in categories:
            if tokens:
                share = f"  ·  {tokens / limit * 100:.1f}%" if limit else ""
                text.append("■ ", style=SYMPHONY_COLORS[_ROLE_TOKENS.get(role, "subtext")])
                text.append(f"{label:<14} ~{tokens:,}{share}\n", style=SYMPHONY_COLORS["subtext"])
        if limit:
            remaining = max(limit - used, 0)
            text.append(f"□ Remaining       ~{remaining:,}  ·  {remaining / limit * 100:.1f}%\n", style=SYMPHONY_COLORS["muted"])
        text.append(f"\nSkills  ·  {len(self.skills)} listed\n", style="bold " + SYMPHONY_COLORS["accent"])
        for skill in self.skills:
            text.append(f"  ■ {skill}\n", style=SYMPHONY_COLORS["accent"])
        if not self.skills:
            text.append("  None listed\n", style=SYMPHONY_COLORS["muted"])
        text.append(f"\nPlugins  ·  {len(self.plugins)} enabled\n", style="bold " + SYMPHONY_COLORS["string"])
        for plugin in self.plugins:
            text.append(f"  □ {plugin}  ·  token cost unavailable\n", style=SYMPHONY_COLORS["string"])
        if not self.plugins:
            text.append("  None enabled\n", style=SYMPHONY_COLORS["muted"])
        text.append(f"\n{self.tool_count} tool schemas  ·  estimated usage", style=SYMPHONY_COLORS["muted_dim"])
        return text


def _human_date(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    return parsed.strftime("%b %d, %Y")


class LearningCard(Container):
    """A diff-modal-style lesson row with a compact header and body."""

    def __init__(self, lesson: Lesson, index: int) -> None:
        self.lesson = lesson
        self.index = index
        super().__init__(classes="learning-card")

    def compose(self):  # type: ignore[no-untyped-def]
        lesson = self.lesson
        confidence_color = SYMPHONY_COLORS["string"] if lesson.confidence >= 0.7 else SYMPHONY_COLORS["type"]
        meta = Text()
        meta.append(f"{round(lesson.confidence * 100)}%", style=f"bold {confidence_color}")
        if lesson.created_at:
            meta.append(f"  {_human_date(lesson.created_at)}", style=SYMPHONY_COLORS["muted"])
        if lesson.source_task:
            meta.append(f"  ·  {lesson.source_task}", style=SYMPHONY_COLORS["muted"])
        with Horizontal(classes="learning-card-header"):
            yield Static("◆", classes="learning-marker")
            yield Static(f"lesson {self.index}", classes="learning-card-title")
            yield Static(meta, classes="learning-meta")
        rows: list[object] = []
        self._append_items(rows, "WHEN TO USE", lesson.applicable_when, SYMPHONY_COLORS["attribute"], "›")
        self._append_items(rows, "WORKED", lesson.worked, SYMPHONY_COLORS["string"], "+")
        self._append_items(rows, "WATCH OUT", lesson.failed, SYMPHONY_COLORS["keyword"], "−")
        yield Static(Group(*rows), classes="learning-body-content")

    @staticmethod
    def _append_items(
        rows: list[object], label: str, items: list[str], color: str, marker: str
    ) -> None:
        if not items:
            return
        rows.append(Text(f"\n{label}", style=color))
        for item in items:
            line = Text("  ")
            line.append(f"{marker}  ", style=color)
            line.append(item, style=SYMPHONY_COLORS["subtext"])
            rows.append(line)


class LearningModal(ModalBase[None]):
    """Memory inspector separating current-session provenance from global facts."""

    CSS = LEARNING_MODAL_CSS

    def __init__(
        self,
        workspace: Path,
        *,
        session_id: str | None = None,
        store: LearningStore | None = None,
    ) -> None:
        super().__init__()
        self.workspace = workspace
        self.session_id = session_id
        self.store = store

    def compose(self):  # type: ignore[no-untyped-def]
        store = self.store or LearningStore(self.workspace, session_id=self.session_id)
        session = self.session_id or store.session_id
        self.store = store
        with Container(id="learning-pane", classes="modal-pane"):
            with Horizontal(id="learning-header"):
                yield Static("learning", id="learning-title")
                yield Static(
                    f"session {session[:8]}" if session else "no active session",
                    id="learning-counter",
                )
                yield ModalCloseButton("esc  close", id="modal-close")
            with TabbedContent(initial="memory-session", id="learning-tabs"):
                with TabPane("Session", id="memory-session"):
                    with ModalScroll(id="session-memory-body", classes="modal-body"):
                        yield Static(
                            store.scoped_markdown("session", session_id=session),
                            id="session-memory-content", classes="learning-content", markup=False,
                        )
                with TabPane("Global", id="memory-global"):
                    with ModalScroll(id="global-memory-body", classes="modal-body"):
                        yield Static(
                            store.scoped_markdown("global"),
                            id="global-memory-content", classes="learning-content", markup=False,
                        )
            yield Static(
                "click tabs to switch   ·   ↑↓ scroll   ·   Esc close",
                id="learning-hint",
                classes="modal-footer",
            )


_STATE_LABEL = {"full": "ON", "name-only": "NAME ONLY", "manual": "MANUAL", "off": "OFF", "omitted": "OVER BUDGET"}


def _skill_card(entry: CatalogEntry):
    """One skill: name, how the catalog lists it and what that costs, description, args, path."""
    skill = entry.skill
    cost = f" · {entry.tokens} tok" if entry.tokens else ""
    with Vertical(classes="extension-card"):
        with Horizontal(classes="extension-card-header"):
            yield Static(skill.name, classes="extension-name", markup=False)
            yield Static(skill.origin, classes="extension-origin", markup=False)
            yield Static(f"{_STATE_LABEL[entry.state]}{cost}", classes=(
                "extension-status enabled" if entry.state in {"full", "name-only"} else "extension-status disabled"
            ), markup=False)
        yield Static(skill.description, classes="extension-description", markup=False)
        if skill.args:
            yield Static(f"args  {render_args(skill.args)}", classes="extension-path", markup=False)
        yield Static(f"SKILL.md  {skill.path}", classes="extension-path", markup=False)


def _plugin_card(plugin: ResolvedPlugin):
    """One plugin: name, scope, enabled state, description, addon status, skipped parts, and root."""
    with Vertical(classes="extension-card"):
        with Horizontal(classes="extension-card-header"):
            yield Static(f"{plugin.name} {plugin.version}".strip(), classes="extension-name", markup=False)
            yield Static(plugin.scope, classes="extension-origin", markup=False)
            yield Static("ENABLED" if plugin.enabled else "DISABLED", classes=(
                "extension-status enabled" if plugin.enabled else "extension-status disabled"
            ))
        if plugin.description:
            yield Static(plugin.description, classes="extension-description", markup=False)
        if plugin.addon_note:
            yield Static(plugin.addon_note, classes="extension-path", markup=False)
        for label, reason in plugin.skipped:
            yield Static(f"skipped  {label}: {reason}", classes="extension-path", markup=False)
        yield Static(str(plugin.root), classes="extension-path", markup=False)


class ExtensionsModal(ModalBase[None]):
    """Show the skills and plugins available to this workspace, what they cost, and what was skipped."""
    CSS = EXTENSIONS_MODAL_CSS

    def __init__(
        self,
        catalog: SkillCatalog,
        plugins: tuple[ResolvedPlugin, ...],
        diagnostics: tuple[Diagnostic, ...] = (),
        *,
        budget: int = 0,
    ) -> None:
        super().__init__()
        self.catalog, self.plugins, self.diagnostics, self.budget = catalog, plugins, diagnostics, budget

    def compose(self):
        total = len(self.catalog.entries) + len(self.plugins)
        with Container(id="extensions-pane", classes="modal-pane"):
            with Horizontal(id="extensions-header"):
                yield Static("Installed extensions", id="extensions-title")
                yield Static(f"{total} total", id="extensions-counter")
                yield ModalCloseButton("Esc  close", id="modal-close")
            yield Static(
                "Skills and plugins available from your Symphony configuration",
                id="extensions-subtitle",
            )
            with ModalScroll(id="extensions-body", classes="modal-body"):
                if not total and not self.diagnostics:
                    yield EmptyState("No extensions installed", "Add one with: symphony skills add <source>  or  symphony plugins add <source>")
                if self.catalog.entries:
                    budget = f" of {self.budget}" if self.budget else ""
                    yield Static(
                        f"SKILLS  ·  {len(self.catalog.entries)}  ·  catalog {self.catalog.tokens}{budget} tokens",
                        classes="extensions-section",
                        markup=False,
                    )
                    for entry in self.catalog.entries:
                        yield from _skill_card(entry)
                if self.plugins:
                    yield Static(f"PLUGINS  ·  {len(self.plugins)}", classes="extensions-section")
                    for plugin in self.plugins:
                        yield from _plugin_card(plugin)
                if self.diagnostics:
                    yield Static(f"NOTICES  ·  {len(self.diagnostics)}", classes="extensions-section")
                    for item in self.diagnostics:
                        yield Static(f"{item.level}  {item.render()}", classes="extension-path", markup=False)
            yield Static("↑↓ scroll   ·   Esc close", classes="modal-footer")




SAMPLE_CODE = '''def load(path):
    """Read the settings."""
    return {"retries": 3, "name": path.stem}
'''


@dataclass(frozen=True)
class ThemeEntry:
    """One row of the picker. ``palette`` is None for Symphony's default theme."""

    name: str
    detail: str
    palette: ThemePalette | None


class ThemePickerScreen(ModalBase[str | None]):
    """Choose a theme by name; ``preview`` is called with each highlighted entry's palette."""

    def __init__(
        self,
        entries: tuple[ThemeEntry, ...],
        current: str,
        preview: Callable[[ThemePalette | None], None],
        note: str = "",
    ) -> None:
        super().__init__()
        self._entries = entries
        self._current = current
        self._preview = preview
        self._note = note
        self._shown = current

    def compose(self) -> ComposeResult:
        with Vertical(id="theme-pane"):
            yield Static(self._title(), id="theme-title", markup=False)
            yield OptionList(*self._options(), id="theme-list", markup=False)
            yield Static(self._sample(), id="theme-sample")

    def on_mount(self) -> None:
        names = [entry.name for entry in self._entries]
        self.query_one("#theme-list", OptionList).highlighted = names.index(self._current) if self._current in names else 0

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        entry = self._entries[event.option_index]
        if entry.name != self._shown:
            self._shown = entry.name
            self._preview(entry.palette)
        self.query_one("#theme-sample", Static).update(self._sample())

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(self._entries[event.option_index].name)

    def _title(self) -> str:
        hint = "↑↓ preview  ·  Enter use  ·  Esc cancel"
        return f"Theme  ·  {hint}" + (f"\n{self._note}" if self._note else "")

    def _options(self) -> list[Option]:
        width = max(len(entry.name) for entry in self._entries)
        options: list[Option] = []
        for entry in self._entries:
            row = Text("● " if entry.name == self._current else "○ ")
            row.append(entry.name.ljust(width + 2), style="bold")
            row.append(entry.detail, style="dim")
            options.append(Option(row, id=entry.name))
        return options

    def _sample(self) -> RenderableType:
        colors = SYMPHONY_COLORS
        status = Text()
        for label, key in (("accent", "accent"), ("success", "string"), ("warning", "number"), ("error", "keyword"), ("muted", "muted")):
            status.append(f" {label} ", style=f"bold {colors[key]}")
        diff = Text()
        diff.append("+ added line\n", style=f"{colors['string']} on {colors.get('diff_added', colors['surface'])}")
        diff.append("- removed line", style=f"{colors['keyword']} on {colors.get('diff_removed', colors['overlay'])}")
        return Group(status, Syntax(SAMPLE_CODE, "python", theme=SYMPHONY_CODE_THEME), diff)
