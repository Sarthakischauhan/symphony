from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Any

_SURFACES = {
    "desktop_app": "Desktop app",
    "work_desktop": "Desktop app",
    "work_web": "Web",
    "web": "Web",
    "work_mobile": "Mobile",
    "mobile": "Mobile",
    "vscode": "VS Code",
    "github_code_review": "Code review",
    "agent_identity": "Agents",
    "unknown": "Other",
    "cli": "CLI",
}


@dataclass(frozen=True)
class UsageShare:
    name: str
    percent: float


@dataclass(frozen=True)
class DailyTokens:
    day: date
    tokens: int


@dataclass(frozen=True)
class DailyWeights:
    day: date
    models: tuple[tuple[str, float], ...]
    surfaces: tuple[tuple[str, float], ...]


@dataclass(frozen=True)
class TokenActivity:
    account: str = ""
    as_of: date | None = None
    lifetime_tokens: int | None = None
    peak_day_tokens: int | None = None
    longest_turn_seconds: int | None = None
    current_streak: int | None = None
    best_streak: int | None = None
    chats: int | None = None
    fast_percent: float | None = None
    reasoning: str = ""
    reasoning_percent: float | None = None
    daily: tuple[DailyTokens, ...] = ()

    def tokens_between(self, start: date, end: date) -> int | None:
        if not self.daily or (self.as_of or self.daily[-1].day) < start:
            return None
        return sum(bucket.tokens for bucket in self.daily if start <= bucket.day <= end)


@dataclass(frozen=True)
class SubscriptionDetails:
    plan: str = ""
    credit_balance: str = ""
    has_credits: bool | None = None
    unlimited_credits: bool | None = None
    spend_limit_reached: bool | None = None
    activity: TokenActivity | None = None
    breakdown: tuple[DailyWeights, ...] = ()
    products: tuple[UsageShare, ...] = ()
    prepaid_usd: float | None = None
    on_demand_used_usd: float | None = None
    on_demand_cap_usd: float | None = None
    on_demand_enabled: bool | None = None
    dashboard_url: str = ""
    missing: tuple[str, ...] = ()

    def shares(self, start: date, end: date, *, surfaces: bool = False) -> tuple[UsageShare, ...]:
        totals: dict[str, float] = defaultdict(float)
        for bucket in self.breakdown:
            if start <= bucket.day <= end:
                for name, weight in bucket.surfaces if surfaces else bucket.models:
                    totals[name] += weight
        total = sum(totals.values())
        if not total:
            return ()
        return tuple(
            UsageShare(name, weight / total * 100)
            for name, weight in sorted(totals.items(), key=lambda pair: (-pair[1], pair[0]))
            if weight > 0
        )


def obj(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def rows(value: Any, limit: int = 4096) -> list[Any]:
    return value[:limit] if isinstance(value, list) else []


def short_text(value: Any, limit: int = 96) -> str:
    if not isinstance(value, str) or len(value) > limit or not value.isprintable():
        return ""
    return value.strip()


def number(value: Any, *, maximum: float = 1e17) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value < 0 or value > maximum:
        return None
    return float(value) if math.isfinite(value) else None


def count(value: Any) -> int | None:
    parsed = number(value)
    return int(value) if parsed is not None and parsed.is_integer() else None


def flag(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def day(value: Any) -> date | None:
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def cents(value: Any) -> float | None:
    if not isinstance(value, dict):
        return None
    raw = value.get("val", 0)
    if isinstance(raw, str):
        try:
            raw = int(raw)
        except ValueError:
            return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not -1e11 <= raw <= 1e11:
        return None
    return abs(raw) / 100


def parse_codex_activity(payload: Any) -> TokenActivity | None:
    root = obj(payload)
    stats = obj(root.get("stats"))
    if not stats:
        return None
    daily: dict[date, DailyTokens] = {}
    for item in rows(stats.get("daily_usage_buckets")):
        item = obj(item)
        when = day(item.get("start_date"))
        tokens = count(item.get("tokens"))
        if when is not None and tokens is not None:
            daily[when] = DailyTokens(when, tokens)
    profile = obj(root.get("profile"))
    return TokenActivity(
        account=short_text(profile.get("display_name")) or short_text(profile.get("username")),
        as_of=day(obj(root.get("metadata")).get("stats_as_of")),
        lifetime_tokens=count(stats.get("lifetime_tokens")),
        peak_day_tokens=count(stats.get("peak_daily_tokens")),
        longest_turn_seconds=count(stats.get("longest_running_turn_sec")),
        current_streak=count(stats.get("current_streak_days")),
        best_streak=count(stats.get("longest_streak_days")),
        chats=count(stats.get("total_threads")),
        fast_percent=number(stats.get("fast_mode_usage_percentage"), maximum=100),
        reasoning=short_text(stats.get("most_used_reasoning_effort")),
        reasoning_percent=number(stats.get("most_used_reasoning_effort_percentage"), maximum=100),
        daily=tuple(daily[key] for key in sorted(daily)[-62:]),
    )


def parse_codex_breakdown(payload: Any) -> tuple[DailyWeights, ...]:
    daily: dict[date, DailyWeights] = {}
    for item in rows(obj(payload).get("data")):
        item = obj(item)
        when = day(item.get("date"))
        if when is None:
            continue
        models: list[tuple[str, float]] = []
        for entry in rows(item.get("models"), 128):
            entry = obj(entry)
            name = short_text(entry.get("model"))
            speed = short_text(entry.get("speed"))
            weight = number(entry.get("credits"))
            if name and weight:
                models.append((f"{name} ({speed})" if speed and speed != "standard" else name, weight))
        surfaces: list[tuple[str, float]] = []
        for key, value in list(obj(item.get("product_surface_usage_values")).items())[:128]:
            weight = number(value)
            if short_text(key) and weight:
                surfaces.append((_SURFACES.get(key, key.replace("_", " ")), weight))
        daily[when] = DailyWeights(when, tuple(models), tuple(surfaces))
    return tuple(daily[key] for key in sorted(daily)[-62:])


def parse_codex_details(payload: Any, profile: Any, breakdown: Any) -> SubscriptionDetails:
    root = obj(payload)
    credits = obj(root.get("credits"))
    balance = credits.get("balance")
    if number(balance) is not None:
        balance = str(balance)
    activity = parse_codex_activity(profile)
    return SubscriptionDetails(
        plan=short_text(root.get("plan_type")),
        credit_balance=short_text(balance),
        has_credits=flag(credits.get("has_credits")),
        unlimited_credits=flag(credits.get("unlimited")),
        spend_limit_reached=flag(obj(root.get("spend_control")).get("reached")),
        activity=activity,
        breakdown=parse_codex_breakdown(breakdown),
        missing=tuple(
            label
            for label, present in (
                ("Token activity", activity is not None),
                ("Model and surface breakdown", isinstance(obj(breakdown).get("data"), list)),
            )
            if not present
        ),
    )


def parse_grok_details(billing: Any, settings: Any) -> SubscriptionDetails:
    config = obj(obj(billing).get("config"))
    settings = obj(settings)
    products: list[UsageShare] = []
    for entry in rows(config.get("productUsage"), 128):
        entry = obj(entry)
        name = short_text(entry.get("product")).removeprefix("PRODUCT_")
        percent = number(entry.get("usagePercent", 0), maximum=10_000)
        if name and name != "UNSPECIFIED" and percent is not None:
            products.append(UsageShare(name.replace("_", " ").title(), percent))
    url = short_text(settings.get("usage_billing_redirect_url"), 512)
    return SubscriptionDetails(
        plan=short_text(settings.get("subscription_tier_display")) or short_text(settings.get("subscription_tier")),
        products=tuple(sorted(products, key=lambda product: (-product.percent, product.name))),
        prepaid_usd=cents(config.get("prepaidBalance")),
        on_demand_used_usd=cents(config.get("onDemandUsed")),
        on_demand_cap_usd=cents(config.get("onDemandCap")),
        on_demand_enabled=flag(settings.get("on_demand_enabled")),
        dashboard_url=url if url.startswith("https://") else "",
        missing=tuple(
            label
            for label, present in (
                ("Billing", isinstance(obj(billing).get("config"), dict)),
                ("Plan settings", bool(settings)),
            )
            if not present
        ),
    )
