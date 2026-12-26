from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from core_ai.oauth.anthropic import OAUTH_BETA
from core_ai.oauth.openai_codex import chatgpt_account_id
from core_ai.oauth.pkce import decode_jwt_payload
from core_ai.oauth.store import load_token, load_valid_token
from core_ai.oauth.types import OAuthToken
from core_ai.oauth.xai import CLI_CHAT_PROXY_BASE_URL, grok_cli_request_headers
from core_ai.providers.credentials import get_provider, provider_api_key, provider_auth_preference
from core_ai.quota_details import (
    SubscriptionDetails,
    cents,
    number,
    obj,
    parse_codex_details,
    parse_grok_details,
    short_text,
)


@dataclass(frozen=True)
class QuotaWindow:
    label: str
    used_percent: float
    resets_at: datetime | None = None
    unit: str = "percent"
    reached: bool | None = None


@dataclass(frozen=True)
class QuotaResult:
    provider: str
    windows: tuple[QuotaWindow, ...] = ()
    message: str = ""
    details: SubscriptionDetails | None = None
    fetched_at: datetime | None = None


def parse_openrouter(payload: Any) -> tuple[QuotaWindow, ...]:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return ()
    labels = (
        ("usage_daily", "Today"),
        ("usage_weekly", "This week"),
        ("usage_monthly", "This month"),
        ("usage", "Total"),
    )
    return tuple(
        QuotaWindow(label, amount, unit="usd")
        for key, label in labels
        if (amount := _amount(data.get(key))) is not None
    )


def parse_vercel(payload: Any) -> tuple[QuotaWindow, ...]:
    if not isinstance(payload, dict):
        return ()
    labels = (("balance", "Balance"), ("total_used", "Total used"))
    return tuple(
        QuotaWindow(label, amount, unit="usd")
        for key, label in labels
        if (amount := _amount(payload.get(key))) is not None
    )


def parse_anthropic(payload: Any) -> tuple[QuotaWindow, ...]:
    if not isinstance(payload, dict):
        return ()
    windows = []
    for name, item in payload.items():
        if not isinstance(item, dict) or (name == "extra_usage" and not item.get("is_enabled")):
            continue
        percent = _percent(item.get("utilization"))
        if percent is not None:
            windows.append(QuotaWindow(name.replace("_", " ").title(), percent, _date(item.get("resets_at"))))
    return tuple(windows)


def parse_openai(payload: Any) -> tuple[QuotaWindow, ...]:
    if not isinstance(payload, dict):
        return ()
    windows: list[QuotaWindow] = []
    windows.extend(_openai_rate_limit_windows(payload.get("rate_limit"), "Codex"))
    windows.extend(_openai_rate_limit_windows(payload.get("code_review_rate_limit"), "Code review"))
    extra = payload.get("additional_rate_limits")
    if isinstance(extra, list):
        for item in extra[:32]:
            if isinstance(item, dict):
                prefix = (
                    short_text(item.get("limit_name") or item.get("title") or item.get("metered_feature"))
                    or "Additional"
                )
                windows.extend(_openai_rate_limit_windows(item, prefix))
    return tuple(windows)


def parse_grok(payload: Any) -> tuple[QuotaWindow, ...]:
    config = obj(obj(payload).get("config"))
    period = obj(config.get("currentPeriod"))
    kind = short_text(period.get("type"))
    label = (
        "Weekly allowance"
        if kind.endswith("_WEEKLY")
        else "Monthly allowance"
        if kind.endswith("_MONTHLY")
        else "Plan allowance"
    )
    used = number(config.get("creditUsagePercent"), maximum=10_000)
    if used is None and "creditUsagePercent" not in config:
        limit, amount = cents(config.get("monthlyLimit")), cents(config.get("used"))
        if limit and amount is not None:
            used, label = amount / limit * 100, "Monthly allowance"
        elif kind.endswith(("_WEEKLY", "_MONTHLY")):
            used = 0
    if used is None:
        return ()
    return (QuotaWindow(label, used, _date(period.get("end")) or _date(config.get("billingPeriodEnd"))),)


class QuotaService:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.transport = transport
        self._cache: dict[str, tuple[str, float, QuotaResult]] = {}

    async def get(self, provider: str, *, refresh: bool = False) -> QuotaResult:
        spec = get_provider(provider)
        preference = await asyncio.to_thread(provider_auth_preference, spec)
        key = provider_api_key(spec)
        if provider in {"openrouter", "vercel"} and key:
            return await self._api_key_usage(provider, key, refresh=refresh)
        if provider not in {"openai", "anthropic", "grok"} or preference == "key" or (preference == "auto" and key):
            message = (
                "Usage is available in the provider dashboard, not through this credential."
                if provider in {"gemini", "grok", "openai"}
                else "Usage unavailable for this provider."
            )
            return QuotaResult(provider, message=message)
        return await self._oauth_usage(provider, refresh=refresh)

    def _cached(self, provider: str, fingerprint: str, *, refresh: bool) -> QuotaResult | None:
        cached = self._cache.get(provider)
        if not refresh and cached and cached[0] == fingerprint and time.monotonic() - cached[1] < 60:
            return cached[2]
        return None

    async def _api_key_usage(self, provider: str, key: str, *, refresh: bool) -> QuotaResult:
        fingerprint = hashlib.sha256(key.encode()).hexdigest()
        cached = self._cached(provider, fingerprint, refresh=refresh)
        if cached is not None:
            return cached
        url = (
            "https://openrouter.ai/api/v1/key"
            if provider == "openrouter"
            else "https://ai-gateway.vercel.sh/v1/credits"
        )
        headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=10, follow_redirects=False) as client:
                response = await client.get(url, headers=headers)
            if response.status_code in (401, 403):
                result = QuotaResult(provider, message="API key rejected; update it with /login.")
            else:
                response.raise_for_status()
                windows = (
                    parse_openrouter(response.json())
                    if provider == "openrouter"
                    else parse_vercel(response.json())
                )
                result = QuotaResult(provider, windows, "" if windows else "Usage unavailable in provider response.")
        except (httpx.HTTPError, ValueError):
            result = QuotaResult(provider, message="Unable to fetch provider usage.")
        self._cache[provider] = (fingerprint, time.monotonic(), result)
        return result

    async def _oauth_usage(self, provider: str, *, refresh: bool) -> QuotaResult:
        try:
            stored = await asyncio.to_thread(load_token, provider)
        except (ValueError, OSError, TypeError):
            stored = None
        if stored is None:
            return QuotaResult(
                provider,
                message="Usage unavailable without a subscription login. See the provider dashboard.",
            )
        fingerprint = _token_fingerprint(stored)
        cached = self._cached(provider, fingerprint, refresh=refresh)
        if cached is not None:
            return cached
        try:
            token = await asyncio.to_thread(load_valid_token, provider)
        except (ValueError, OSError, TypeError):
            token = None
        if token is None:
            return QuotaResult(provider, message="Login expired; sign in again with /login.")
        fingerprint = _token_fingerprint(token)
        try:
            result = await self._subscription(provider, token)
        except (httpx.HTTPError, ValueError, TypeError):
            result = QuotaResult(provider, message="Unable to fetch provider usage.")
        self._cache[provider] = (fingerprint, time.monotonic(), result)
        return result

    async def _subscription(self, provider: str, token: OAuthToken) -> QuotaResult:
        headers = {"Authorization": f"Bearer {token.access_token}", "Accept": "application/json"}
        now = datetime.now(timezone.utc)
        async with httpx.AsyncClient(transport=self.transport, timeout=10, follow_redirects=False) as client:
            if provider == "openai":
                return await _openai_subscription(client, token, headers, now)
            if provider == "grok":
                return await _grok_subscription(client, token, headers, now)
            return await _anthropic_subscription(client, headers, now)


quota_service = QuotaService()


def _token_fingerprint(token: OAuthToken) -> str:
    return hashlib.sha256((token.access_token + "\0" + token.account_id).encode()).hexdigest()


async def _openai_subscription(
    client: httpx.AsyncClient,
    token: OAuthToken,
    headers: dict[str, str],
    now: datetime,
) -> QuotaResult:
    account = token.account_id or chatgpt_account_id(token.access_token, token.id_token)
    if account:
        headers["ChatGPT-Account-Id"] = account
    headers["originator"] = "symphony"
    base = "https://chatgpt.com/backend-api/wham"
    today = now.date()
    start = min(today.replace(day=1), today - timedelta(days=6))
    (status, usage), (_, profile), (_, breakdown) = await asyncio.gather(
        _read_json(client, base + "/usage", headers),
        _read_json(client, base + "/profiles/me", headers),
        _read_json(
            client,
            base + "/usage/daily-token-usage-breakdown",
            headers,
            params={"start_date": start.isoformat()},
        ),
    )
    if status in (401, 403):
        return QuotaResult("openai", message=_status_message(status))
    windows = parse_openai(usage)
    details = parse_codex_details(usage, profile, breakdown)
    message = (
        ""
        if windows
        else ("Usage limits unavailable in provider response." if status == 200 else _status_message(status))
    )
    return QuotaResult("openai", windows, message, details, now)


async def _grok_subscription(
    client: httpx.AsyncClient,
    token: OAuthToken,
    headers: dict[str, str],
    now: datetime,
) -> QuotaResult:
    account = await _grok_account(client, token, headers)
    if not account:
        return QuotaResult("grok", message="Unable to identify Grok account; sign in again with /login.")
    headers.update(grok_cli_request_headers())
    headers["x-userid"] = account
    (status, billing), (_, settings) = await asyncio.gather(
        _read_json(client, CLI_CHAT_PROXY_BASE_URL + "/billing", headers, params={"format": "credits"}),
        _read_json(client, CLI_CHAT_PROXY_BASE_URL + "/settings", headers),
    )
    details = parse_grok_details(billing, settings)
    if details.dashboard_url:
        return QuotaResult(
            "grok",
            message="Usage is managed by your team.",
            details=SubscriptionDetails(plan=details.plan, dashboard_url=details.dashboard_url),
            fetched_at=now,
        )
    if status in (401, 403):
        return QuotaResult("grok", message=_status_message(status))
    windows = parse_grok(billing)
    has_details = bool(windows or details.products or details.prepaid_usd is not None or details.on_demand_used_usd is not None)
    message = (
        ""
        if has_details
        else ("Usage unavailable in provider response." if status == 200 else _status_message(status))
    )
    return QuotaResult("grok", windows, message, details, now)


async def _anthropic_subscription(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    now: datetime,
) -> QuotaResult:
    headers["anthropic-beta"] = OAUTH_BETA
    status, payload = await _read_json(client, "https://api.anthropic.com/api/oauth/usage", headers)
    if status != 200:
        return QuotaResult("anthropic", message=_status_message(status))
    windows = parse_anthropic(payload)
    return QuotaResult(
        "anthropic",
        windows,
        "" if windows else "Usage unavailable in provider response.",
        fetched_at=now,
    )


async def _read_json(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    *,
    params: dict[str, str] | None = None,
) -> tuple[int, Any]:
    try:
        async with client.stream("GET", url, headers=headers, params=params) as response:
            if response.status_code != 200:
                return response.status_code, None
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > 1024 * 1024:
                    return 0, None
                body.extend(chunk)
            return 200, json.loads(body)
    except (httpx.HTTPError, ValueError, RecursionError):
        return 0, None


async def _grok_account(client: httpx.AsyncClient, token: OAuthToken, headers: dict[str, str]) -> str:
    if token.account_id:
        return short_text(token.account_id)
    claims = decode_jwt_payload(token.access_token)
    if claims.get("principal_type") == "Team":
        return short_text(claims.get("principal_id"))
    _, profile = await _read_json(client, "https://auth.x.ai/oauth2/userinfo", headers)
    return short_text(obj(profile).get("sub"))


def _status_message(status: int) -> str:
    if status in (401, 403):
        return "Login rejected; sign in again with /login."
    return "Unable to fetch provider usage."


def _openai_rate_limit_windows(pool: Any, prefix: str) -> list[QuotaWindow]:
    if not isinstance(pool, dict):
        return []
    nested = pool.get("rate_limit")
    if isinstance(nested, dict):
        pool = nested
    windows: list[QuotaWindow] = []
    for key in ("primary_window", "secondary_window"):
        item = pool.get(key)
        if not isinstance(item, dict):
            continue
        percent = number(item.get("used_percent"), maximum=10_000)
        if percent is None:
            continue
        seconds = item.get("limit_window_seconds")
        period = key.replace("_window", "").title()
        if isinstance(seconds, int) and not isinstance(seconds, bool) and seconds > 0:
            for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
                if seconds % size == 0:
                    period = f"{seconds // size} {unit}"
                    break
        reset = _date(item.get("reset_at"))
        after = number(item.get("reset_after_seconds"), maximum=1e9)
        if reset is None and after is not None:
            reset = _date(time.time() + after)
        reached = pool.get("limit_reached") if isinstance(pool.get("limit_reached"), bool) else None
        windows.append(QuotaWindow(f"{prefix} · {period}", percent, reset, reached=reached))
    return windows


def _percent(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and 0 <= value <= 100 else None


def _date(value: Any) -> datetime | None:
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, timezone.utc)
        if isinstance(value, str):
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return result if result.tzinfo else result.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _amount(value: Any) -> float | None:
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    return (
        value
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0
        else None
    )
