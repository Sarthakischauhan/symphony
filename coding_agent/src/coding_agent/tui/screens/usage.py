"""Account quota usage and session cost breakdown modal screens."""

from __future__ import annotations

import asyncio
import re
import sys
from datetime import datetime, timedelta, timezone

from core_ai.models.pricing import format_cost
from core_ai.providers.credentials import configured_provider_ids, get_provider
from core_ai.quota import QuotaResult, quota_service
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal
from textual.widgets import Input, Static

from coding_agent.tui.base import ModalBase, ModalCloseButton, ModalScroll, loading_skeleton
from coding_agent.tui.responsive import NARROW_WIDTH
from coding_agent.tui.theme import SYMPHONY_COLORS


class CostBreakdownScreen(ModalBase[None]):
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


class UsageScreen(ModalBase[None]):

    CSS = """
    UsageScreen { align: center middle; background: $palette-background 65%; }
    #usage-pane { width: 94%; max-width: 108; height: 90%; border: round $palette-panel-edge-focus; background: $palette-background; color: $palette-foreground; padding: 1 2; }
    #usage-header { height: 2; }
    #usage-title { width: 1fr; height: 1; text-style: bold; }
    #usage-header #modal-close { width: auto; height: 1; color: $palette-subtext; }
    #usage-header #modal-close:focus { color: $palette-accent; }
    #usage-providers { height: auto; min-height: 1; }
    #usage-period { height: auto; min-height: 1; color: $palette-subtext; }
    #usage-search { height: 3; margin: 1 0; background: $palette-surface; color: $palette-foreground; border: tall $palette-edge; }
    #usage-search:focus { border: tall $palette-accent; }
    #usage-search > .input--placeholder { color: $palette-muted; }
    #usage-body { height: 1fr; scrollbar-size: 1 1; scrollbar-color: $palette-panel-edge-focus; }
    #usage-results { height: auto; }
    #usage-hint { height: auto; color: $palette-subtext; padding-top: 1; }
    """
    BINDINGS = [
        *ModalBase.BINDINGS,
        Binding("ctrl+r", "refresh_usage", "Refresh", show=False, priority=True),
        Binding("r", "refresh_usage", "Refresh", show=False),
        Binding("left", "provider(-1)", "Previous provider", show=False),
        Binding("right", "provider(1)", "Next provider", show=False),
        Binding("1", "period(0)", "Today", show=False),
        Binding("2", "period(1)", "7 days", show=False),
        Binding("3", "period(2)", "Month", show=False),
        Binding("slash", "search_usage", "Search", show=False),
    ]
    PERIODS = ("Today", "Last 7 days", "This month")

    def __init__(self, provider: str = "") -> None:
        super().__init__()
        self._preferred = provider
        self._providers: tuple[str, ...] = ()
        self._selected = 0
        self._period = 1
        self._results: dict[str, QuotaResult] = {}
        self._pending: set[str] = set()
        self._search = ""

    def compose(self):
        with Container(id="usage-pane", classes="modal-pane"):
            with Horizontal(id="usage-header"):
                yield Static("Account usage", id="usage-title")
                yield ModalCloseButton("Esc", id="modal-close")
            yield Static("", id="usage-providers", markup=False)
            yield Static("", id="usage-period", markup=False)
            yield Input(placeholder="Filter models or products (/ to focus)", id="usage-search")
            with ModalScroll(id="usage-body"):
                yield Static(loading_skeleton("Loading provider usage…"), id="usage-results", markup=False)
            yield Static(
                "←→ provider  ·  Esc close" if self.app.size.width < NARROW_WIDTH else
                "← → providers  ·  1 Today  2 7d  3 Month  ·  / search  ·  Ctrl+R refresh  ·  Esc close",
                id="usage-hint", markup=False,
            )

    def on_mount(self) -> None:
        self.query_one("#usage-body").focus()
        self._load(False)

    def action_refresh_usage(self) -> None:
        self._load(True)

    def action_provider(self, step: int) -> None:
        if self._providers:
            self._selected = (self._selected + step) % len(self._providers)
            self._search = ""
            self.query_one("#usage-search", Input).value = ""
            self.query_one("#usage-body").scroll_home(animate=False)
            self.restyle()

    def action_period(self, index: int) -> None:
        self._period = index
        self.query_one("#usage-body").scroll_home(animate=False)
        self.restyle()

    def action_search_usage(self) -> None:
        self.query_one("#usage-search", Input).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "usage-search":
            self._search = event.value.casefold().strip()
            self.restyle()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "usage-search":
            self.query_one("#usage-body").focus()

    def _load(self, refresh: bool) -> None:
        previous = self._providers[self._selected] if self._providers else self._preferred
        modals = sys.modules.get("coding_agent.tui.screens.modals")
        provider_ids = modals.__dict__.get("configured_provider_ids", configured_provider_ids) if modals else configured_provider_ids
        try:
            self._providers = provider_ids()
        except Exception:
            self._providers = ()
        self._selected = self._providers.index(previous) if previous in self._providers else 0
        self._results = {}
        self._pending = set(self._providers)
        self.restyle()
        self.run_worker(self._fetch(refresh), group="usage", exclusive=True)

    async def _fetch(self, refresh: bool) -> None:
        modals = sys.modules.get("coding_agent.tui.screens.modals")
        service = modals.__dict__.get("quota_service", quota_service) if modals else quota_service

        async def load(provider: str) -> None:
            try:
                result = await service.get(provider, refresh=refresh)
            except Exception:
                result = QuotaResult(provider, message="Unable to load provider usage. Press R to retry.")
            if self.is_mounted:
                self._results[provider] = result
                self._pending.discard(provider)
                self.restyle()

        await asyncio.gather(*(load(provider) for provider in self._providers))

    def restyle(self) -> None:
        if not self.is_mounted:
            return
        selected = self._providers[self._selected] if self._providers else ""
        tabs = Text()
        for index, provider in enumerate(self._providers):
            if index:
                tabs.append("  ·  ", style=SYMPHONY_COLORS["muted"])
            label = "ChatGPT" if provider == "openai" else get_provider(provider).label
            tabs.append(label, style=("bold " + SYMPHONY_COLORS["accent"]) if provider == selected else SYMPHONY_COLORS["subtext"])
        self.query_one("#usage-providers", Static).update(tabs)
        period = Text("Activity: ", style=SYMPHONY_COLORS["subtext"])
        for index, name in enumerate(self.PERIODS):
            if index:
                period.append("  ")
            period.append(name, style=("bold " + SYMPHONY_COLORS["accent"]) if index == self._period else SYMPHONY_COLORS["muted"])
        self.query_one("#usage-period", Static).update(period)
        self.query_one("#usage-period").display = selected == "openai"
        self.query_one("#usage-search").display = selected in {"openai", "grok"}
        hint = "←→ providers · "
        if selected == "openai":
            hint += "1 Today  2 7d  3 Month · "
        if selected in {"openai", "grok"}:
            hint += "/ filter · "
        hint += "Ctrl+R refresh · ↑↓ scroll · Esc"
        if self.app.size.width < NARROW_WIDTH:
            hint = "←→ provider  ·  Esc close"
        self.query_one("#usage-hint", Static).update(hint)
        if selected in self._pending:
            content = loading_skeleton("Loading provider usage…")
        else:
            result = self._results.get(selected)
            content = self._format([result] if result else [], period=self._period, search=self._search)
        self.query_one("#usage-results", Static).update(content)

    @staticmethod
    def _format(results: list[QuotaResult], *, period: int = 1, search: str = "") -> Text:
        if not results:
            return Text("No providers configured. Use /login to add one.")
        text = Text()
        now = datetime.now(timezone.utc)
        for index, result in enumerate(results):
            if index:
                text.append("\n\n")
            details = result.details
            label = "ChatGPT" if result.provider == "openai" and details else get_provider(result.provider).label
            text.append(label, style="bold")
            if details and details.plan:
                text.append(f"  ·  {details.plan}", style="bold " + SYMPHONY_COLORS["accent"])
            if details and details.activity and details.activity.account:
                text.append(f"  ·  {details.activity.account}", style=SYMPHONY_COLORS["subtext"])
            if result.fetched_at:
                text.append(f"\nUpdated {result.fetched_at.astimezone().strftime('%b %d, %H:%M %Z')} · provider account", style=SYMPHONY_COLORS["subtext"])
            if result.message:
                text.append(f"\n  {result.message}", style=SYMPHONY_COLORS["subtext"])
            for window in result.windows:
                label = _window_label(window.label)
                color = SYMPHONY_COLORS["accent"] if "5 hours" in label.lower() else SYMPHONY_COLORS["type"] if "7 days" in label.lower() or "weekly" in label.lower() else SYMPHONY_COLORS["attribute"]
                if window.unit == "percent":
                    text.append(f"\n\n{label}\n")
                    _usage_meter(text, window.used_percent, color)
                    text.append(f"  {window.used_percent:g}% used")
                    if details:
                        text.append(f" · {max(0, 100 - window.used_percent):g}% left", style=SYMPHONY_COLORS["subtext"])
                    if window.reached:
                        text.append(" · Limit reached", style=SYMPHONY_COLORS["keyword"])
                else:
                    text.append(f"\n{label}: ${window.used_percent:g}")
                if window.resets_at:
                    text.append(f" · {_reset_label(window.resets_at, now)}", style=SYMPHONY_COLORS["subtext"])
                    if details:
                        text.append(f"\n{window.resets_at.astimezone().strftime('%b %d, %H:%M %Z')}", style=SYMPHONY_COLORS["muted"])
            if details:
                _usage_details(text, result, now, period, search)
        return text


def _usage_meter(text: Text, percent: float, color: str, *, width: int = 22) -> None:
    filled = round(max(0, min(percent, 100)) * width / 100)
    text.append("█" * filled, style=color)
    text.append("░" * (width - filled), style=SYMPHONY_COLORS["panel_edge_focus"])


def _usage_section(text: Text, title: str) -> None:
    text.append(f"\n\n{title}", style="bold " + SYMPHONY_COLORS["foreground"])


def _usage_value(text: Text, label: str, value: object) -> None:
    if value is not None and value != "":
        text.append(f"\n{label}: ", style=SYMPHONY_COLORS["subtext"])
        text.append(str(value), style=SYMPHONY_COLORS["foreground"])


def _usage_details(text: Text, result: QuotaResult, now: datetime, period: int, search: str) -> None:
    details = result.details
    if details is None:
        return
    if details.dashboard_url:
        _usage_value(text, "Team usage page", details.dashboard_url)
        return
    if result.provider == "openai":
        _usage_section(text, "Credits and spend")
        balance = "Unlimited" if details.unlimited_credits else details.credit_balance
        if not balance and details.has_credits is not None:
            balance = "Available" if details.has_credits else "None reported"
        _usage_value(text, "Credit balance", balance or "Not reported")
        _usage_value(text, "Spend limit", "Not reported" if details.spend_limit_reached is None else "Reached" if details.spend_limit_reached else "Not reached")
        today = now.date()
        start = (today, today - timedelta(days=6), today.replace(day=1))[period]
        _usage_section(text, f"Token activity · {UsageScreen.PERIODS[period]} (UTC)")
        activity = details.activity
        if activity:
            count = activity.tokens_between(start, today)
            _usage_value(text, "Tokens", f"{count:,}" if count is not None else "Not reported for this period")
            if activity.as_of:
                _usage_value(text, "Stats through", activity.as_of.isoformat())
        else:
            _usage_value(text, "Tokens", "Unavailable")
        for title, surfaces in (("Model share", False), ("Surface share", True)):
            _usage_section(text, title + " · weighted usage")
            shares = details.shares(start, today, surfaces=surfaces)
            matches = [share for share in shares if surfaces or search in share.name.casefold()]
            if not matches:
                text.append("\nNo matching activity" if shares else "\nNot reported for this period", style=SYMPHONY_COLORS["subtext"])
            for share in matches:
                text.append(f"\n{share.name}  {share.percent:.1f}%")
                text.append("\n")
                _usage_meter(text, share.percent, SYMPHONY_COLORS["accent"], width=18)
        if activity:
            _usage_section(text, "Lifetime activity")
            for label, value in (("Tokens", activity.lifetime_tokens), ("Peak day tokens", activity.peak_day_tokens),
                                 ("Chats", activity.chats), ("Current streak (days)", activity.current_streak),
                                 ("Longest streak (days)", activity.best_streak), ("Longest turn (seconds)", activity.longest_turn_seconds)):
                _usage_value(text, label, f"{value:,}" if value is not None else None)
            _usage_value(text, "Fast mode", f"{activity.fast_percent:g}%" if activity.fast_percent is not None else None)
            if activity.reasoning:
                suffix = f" ({activity.reasoning_percent:g}%)" if activity.reasoning_percent is not None else ""
                _usage_value(text, "Favorite reasoning effort", activity.reasoning + suffix)
    if result.provider == "grok":
        _usage_section(text, "Product usage · current allowance")
        matches = [product for product in details.products if search in product.name.casefold()]
        if not matches:
            text.append("\nNo matching products" if details.products else "\nNot reported by Grok", style=SYMPHONY_COLORS["subtext"])
        for product in matches:
            text.append(f"\n{product.name}  {product.percent:g}% used\n")
            _usage_meter(text, product.percent, SYMPHONY_COLORS["accent"], width=18)
        _usage_section(text, "Credits and pay-as-you-go")
        for label, value in (("Bought credits left", details.prepaid_usd), ("Pay-as-you-go spent", details.on_demand_used_usd), ("Pay-as-you-go cap", details.on_demand_cap_usd)):
            _usage_value(text, label, f"${value:,.2f}" if value is not None else "Not reported")
        _usage_value(text, "Pay-as-you-go", "Not reported" if details.on_demand_enabled is None else "Enabled" if details.on_demand_enabled else "Disabled")
    if details.missing:
        text.append("\n\nUnavailable: " + ", ".join(details.missing), style=SYMPHONY_COLORS["subtext"])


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


__all__ = ["CostBreakdownScreen", "UsageScreen"]
