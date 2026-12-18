import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.screens.modals import UsageScreen
from coding_agent.tui.theme import SYMPHONY_COLORS
from core_ai.quota import QuotaResult, QuotaWindow
from textual.widgets import Static


def test_usage_meters_use_context_glyphs_and_window_colors():
    rendered = UsageScreen._format([QuotaResult("openai", (
        QuotaWindow("Codex · 5 hour", 50),
        QuotaWindow("Codex · 7 day", 100),
        QuotaWindow("Other", 0),
    ))])
    assert "█" * 11 + "░" * 11 in rendered.plain
    assert "█" * 22 in rendered.plain
    assert "░" * 22 in rendered.plain
    assert any(span.style == SYMPHONY_COLORS["accent"] for span in rendered.spans)
    assert any(span.style == SYMPHONY_COLORS["type"] for span in rendered.spans)


def test_usage_labels_are_consistent_and_keep_additional_pools():
    results = [
        QuotaResult("openai", (QuotaWindow("Codex · 5 hour", 25), QuotaWindow("Codex · 7 day", 50), QuotaWindow("Spark · 7 day", 10))),
        QuotaResult("anthropic", (QuotaWindow("Five Hour", 20), QuotaWindow("Seven Day", 30), QuotaWindow("Seven Day Sonnet", 40))),
    ]
    text = UsageScreen._format(results).plain
    assert "Codex" not in text
    assert text.count("\n5 hours\n") == 2
    assert text.count("\n7 days\n") == 2
    assert "Spark · 7 days" in text
    assert "7 days · Sonnet" in text


def test_usage_layout_and_relative_resets():
    now = datetime.now(timezone.utc)
    result = QuotaResult("openai", (
        QuotaWindow("5 hour", 25, now + timedelta(hours=2, minutes=5)),
        QuotaWindow("7 day", 60, now + timedelta(days=2, hours=3)),
        QuotaWindow("Expired", 0, now - timedelta(seconds=1)),
    ))
    text = UsageScreen._format([result]).plain
    assert "OpenAI\n\n5 hours\n█" in text
    assert "7 days\n█" in text
    assert "resets in 2 hours" in text
    assert "resets in 2 days" in text
    assert "reset time passed" in text


def test_usage_opens_without_blocking_and_refreshes(monkeypatch, tmp_path: Path):
    calls = []
    gate = None

    async def fetch(provider, *, refresh=False):
        calls.append((provider, refresh))
        await gate.wait()
        return QuotaResult(provider, (QuotaWindow("Weekly", 42),))

    monkeypatch.setattr("coding_agent.tui.screens.modals.configured_provider_ids", lambda: ("openai",))
    monkeypatch.setattr("coding_agent.tui.screens.modals.quota_service.get", fetch)
    app = CodingAgentApp(workspace=tmp_path)

    async def run():
        nonlocal gate
        gate = asyncio.Event()
        async with app.run_test() as pilot:
            await app._command_manager.run("/usage")
            await pilot.pause()
            assert isinstance(app.screen, UsageScreen)
            loading = str(app.screen.query_one("#usage-results", Static).render())
            assert "Loading" in loading and "━" in loading
            gate.set()
            await pilot.pause()
            assert "42% used" in str(app.screen.query_one("#usage-results", Static).render())
            await pilot.press("r")
            await pilot.pause()
            assert calls == [("openai", False), ("openai", True)]
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, UsageScreen)

    asyncio.run(run())


def test_usage_failure_replaces_skeleton_and_refresh_retries(monkeypatch, tmp_path: Path):
    calls = 0

    async def fetch(provider, *, refresh=False):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("failed")
        return QuotaResult(provider, (QuotaWindow("Weekly", 42),))

    monkeypatch.setattr("coding_agent.tui.screens.modals.configured_provider_ids", lambda: ("openai",))
    monkeypatch.setattr("coding_agent.tui.screens.modals.quota_service.get", fetch)
    app = CodingAgentApp(workspace=tmp_path)

    async def run():
        async with app.run_test() as pilot:
            await app._command_manager.run("/usage")
            await pilot.pause()
            assert "Unable to load" in str(app.screen.query_one("#usage-results", Static).render())
            await pilot.press("r")
            await pilot.pause()
            assert "42% used" in str(app.screen.query_one("#usage-results", Static).render())

    asyncio.run(run())


def test_subscription_dashboard_navigation_filter_and_theme(monkeypatch, tmp_path):
    from coding_agent.tui.theme import ThemePalette, base_palette, load_theme, packaged_theme_path, publish_theme
    from core_ai.quota_details import DailyTokens, DailyWeights, SubscriptionDetails, TokenActivity, UsageShare
    from textual.widgets import Input

    today = datetime.now(timezone.utc).date()
    calls = []

    async def fetch(provider, *, refresh=False):
        calls.append((provider, refresh))
        if provider == "openai":
            return QuotaResult(provider, (QuotaWindow("Codex · 5 hour", 30),), details=SubscriptionDetails(
                plan="Pro", credit_balance="15", activity=TokenActivity(
                    account="Example", as_of=today, lifetime_tokens=999_000, daily=(DailyTokens(today, 20_000),)),
                breakdown=(DailyWeights(today, (("model-a", 3), ("model-b", 1)), (("CLI", 4),)),)))
        return QuotaResult(provider, (QuotaWindow("Weekly allowance", 45),), details=SubscriptionDetails(
            plan="SuperGrok", products=(UsageShare("Grok Build", 18), UsageShare("Grok Chat", 27)),
            prepaid_usd=5, on_demand_used_usd=0))

    monkeypatch.setattr("coding_agent.tui.screens.modals.configured_provider_ids", lambda: ("openai", "grok"))
    monkeypatch.setattr("coding_agent.tui.screens.modals.quota_service.get", fetch)
    app = CodingAgentApp(workspace=tmp_path)

    async def run():
        async with app.run_test(size=(84, 30)) as pilot:
            app.push_screen(UsageScreen("openai"))
            await pilot.pause()

            def content():
                return app.screen.query_one("#usage-results", Static).content

            assert "ChatGPT" in content().plain and "model-a" in content().plain
            await pilot.press("1")
            await pilot.pause()
            assert "Today (UTC)" in content().plain
            assert "20,000" in content().plain
            await pilot.press("slash")
            await pilot.pause()
            field = app.screen.query_one("#usage-search", Input)
            assert field.has_focus
            field.value = "model-b"
            await pilot.pause()
            assert "model-b" in content().plain and "model-a" not in content().plain
            await pilot.press("enter", "right")
            await pilot.pause()
            assert "SuperGrok" in content().plain
            assert "Grok Build" in content().plain and "$5.00" in content().plain
            assert field.value == ""
            assert not app.screen.query_one("#usage-period").display
            app.show_theme(ThemePalette("light", base_palette("light"), False))
            await pilot.pause()
            assert any(span.style == SYMPHONY_COLORS["accent"] for span in content().spans)
            app.show_theme(ThemePalette("terminal", base_palette("dark-ansi"), True))
            await pilot.pause()
            assert any(span.style == SYMPHONY_COLORS["accent"] for span in content().spans)
            await pilot.press("ctrl+r")
            await pilot.pause()
            assert calls.count(("grok", True)) == 1
            assert "Grok Build" in content().plain
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, UsageScreen)

    try:
        asyncio.run(run())
    finally:
        publish_theme(load_theme(packaged_theme_path()))


def test_usage_reports_unknown_and_over_limit_without_fake_money():
    from core_ai.quota_details import SubscriptionDetails

    result = QuotaResult("grok", (QuotaWindow("Plan allowance", 125),),
                         details=SubscriptionDetails(plan="SuperGrok"))
    text = UsageScreen._format([result]).plain
    assert "125% used · 0% left" in text
    assert "Bought credits left: Not reported" in text
    assert "$125" not in text
