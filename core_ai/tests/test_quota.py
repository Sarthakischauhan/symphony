import asyncio

import httpx
import pytest

from core_ai.oauth.types import OAuthToken
from core_ai.quota import QuotaService, parse_anthropic, parse_openai


def test_openai_parses_single_and_extra_windows():
    windows = parse_openai({"rate_limit": {"primary_window": {"used_percent": 25, "limit_window_seconds": 604800, "reset_at": 1800000000}}, "additional_rate_limits": [{"limit_name": "Spark", "rate_limit": {"primary_window": {"used_percent": 10}}}]})
    assert [(w.label, w.used_percent) for w in windows] == [("Codex · 7 day", 25), ("Spark · Primary", 10)]
    assert windows[0].resets_at is not None


def test_anthropic_parses_partial_and_malformed_windows():
    windows = parse_anthropic({"five_hour": None, "seven_day": {"utilization": 45, "resets_at": "2026-11-01T12:00:00Z"}, "bad": {"utilization": "20"}, "extra_usage": {"is_enabled": False, "utilization": 0}})
    assert len(windows) == 1
    assert windows[0].label == "Seven Day"
    assert windows[0].resets_at is not None
    assert parse_anthropic([]) == ()
    assert parse_openai({"rate_limit": {"primary_window": {"used_percent": float("nan")}}}) == ()


@pytest.mark.parametrize("status,payload,expected", [(200, {"five_hour": {"utilization": 22}}, ""), (401, {}, "Login rejected"), (200, [], "Usage unavailable")])
def test_fetch_and_cache(monkeypatch, status, payload, expected):
    token = OAuthToken(access_token="secret")
    monkeypatch.setattr("core_ai.quota.load_token", lambda _: token)
    monkeypatch.setattr("core_ai.quota.load_valid_token", lambda _: token)
    calls = []

    def handler(request):
        calls.append(request)
        assert request.headers["authorization"] == "Bearer secret"
        assert request.headers["anthropic-beta"]
        return httpx.Response(status, json=payload)

    async def run():
        service = QuotaService(transport=httpx.MockTransport(handler))
        first = await service.get("anthropic")
        assert expected in first.message
        assert await service.get("anthropic") == first
        assert len(calls) == 1
        await service.get("anthropic", refresh=True)
        assert len(calls) == 2

    asyncio.run(run())


def test_api_key_usage_and_unsupported_providers(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-secret")
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "vercel-secret")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-secret")
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.host == "openrouter.ai":
            assert request.headers["authorization"] == "Bearer or-secret"
            return httpx.Response(200, json={"data": {"usage": 1.5, "usage_daily": 0.25, "usage_weekly": 1, "usage_monthly": 1.5}})
        if request.url.host == "ai-gateway.vercel.sh":
            assert request.headers["authorization"] == "Bearer vercel-secret"
            return httpx.Response(200, json={"balance": "95.50", "total_used": "4.50"})
        raise AssertionError(request.url)

    async def run():
        service = QuotaService(transport=httpx.MockTransport(handler))
        openrouter = await service.get("openrouter")
        vercel = await service.get("vercel")
        gemini = await service.get("gemini")
        assert [(item.label, item.used_percent) for item in openrouter.windows] == [("Today", 0.25), ("This week", 1), ("This month", 1.5), ("Total", 1.5)]
        assert [(item.label, item.used_percent) for item in vercel.windows] == [("Balance", 95.5), ("Total used", 4.5)]
        assert "dashboard" in gemini.message.lower()
        assert not any(request.url.host == "generativelanguage.googleapis.com" for request in calls)
        assert await service.get("ollama")
        assert "unavailable" in (await service.get("local")).message.lower()

    asyncio.run(run())


def test_missing_and_expired_credentials(monkeypatch):
    monkeypatch.setattr("core_ai.quota.load_token", lambda _: None)
    async def run():
        service = QuotaService()
        assert "subscription login" in (await service.get("openai")).message
        assert "dashboard" in (await service.get("grok")).message.lower()
        monkeypatch.setattr("core_ai.quota.load_token", lambda _: OAuthToken(access_token="expired"))
        monkeypatch.setattr("core_ai.quota.load_valid_token", lambda _: None)
        assert "expired" in (await service.get("openai")).message
    asyncio.run(run())


def test_chatgpt_details_use_account_headers_and_partial_failures(monkeypatch):
    from datetime import datetime, timedelta, timezone

    token = OAuthToken(access_token="codex-secret", account_id="account-1")
    monkeypatch.setattr("core_ai.quota.load_token", lambda _: token)
    monkeypatch.setattr("core_ai.quota.load_valid_token", lambda _: token)
    monkeypatch.setattr("core_ai.quota.provider_auth_preference", lambda _: "oauth")
    today = datetime.now(timezone.utc).date()
    yesterday = today - timedelta(days=1)
    calls = []

    def handler(request):
        calls.append(request)
        assert request.url.host == "chatgpt.com"
        assert request.headers["authorization"] == "Bearer codex-secret"
        assert request.headers["chatgpt-account-id"] == "account-1"
        if request.url.path.endswith("/usage"):
            return httpx.Response(200, json={
                "plan_type": "pro",
                "rate_limit": {"primary_window": {"used_percent": 45, "limit_window_seconds": 18000}},
                "credits": {"balance": "42.5", "has_credits": True},
                "spend_control": {"reached": False},
            })
        if request.url.path.endswith("/profiles/me"):
            return httpx.Response(200, json={
                "profile": {"display_name": "Example"},
                "stats": {"lifetime_tokens": 8_000_000, "longest_running_turn_sec": 600,
                          "daily_usage_buckets": [{"start_date": yesterday.isoformat(), "tokens": 12_000},
                                                  {"start_date": today.isoformat(), "tokens": 7_000}]},
                "metadata": {"stats_as_of": today.isoformat()},
            })
        assert request.url.params["start_date"] == min(today.replace(day=1), today - timedelta(days=6)).isoformat()
        if len(calls) > 3:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": [{
            "date": today.isoformat(),
            "models": [{"model": "model-a", "speed": "fast", "credits": 3}, {"model": "model-b", "credits": 1}],
            "product_surface_usage_values": {"work_web": 2, "web": 1, "cli": 1},
        }]})

    async def run():
        service = QuotaService(transport=httpx.MockTransport(handler))
        result = await service.get("openai")
        assert result.windows[0].used_percent == 45
        assert result.details.plan == "pro"
        assert result.details.credit_balance == "42.5"
        assert result.details.activity.tokens_between(yesterday, today) == 19_000
        assert result.details.activity.longest_turn_seconds == 600
        assert [(s.name, s.percent) for s in result.details.shares(today, today)] == [("model-a (fast)", 75), ("model-b", 25)]
        assert [(s.name, s.percent) for s in result.details.shares(today, today, surfaces=True)] == [("Web", 75), ("CLI", 25)]
        assert result.fetched_at is not None
        assert await service.get("openai") == result
        assert len(calls) == 3
        renewed = await service.get("openai", refresh=True)
        assert renewed.windows == result.windows
        assert renewed.details.activity == result.details.activity
        assert renewed.details.missing == ("Model and surface breakdown",)
        assert len(calls) == 6

    asyncio.run(run())


def test_grok_subscription_billing_and_settings(monkeypatch):
    token = OAuthToken(access_token="grok-secret")
    monkeypatch.setattr("core_ai.quota.load_token", lambda _: token)
    monkeypatch.setattr("core_ai.quota.load_valid_token", lambda _: token)
    monkeypatch.setattr("core_ai.quota.provider_auth_preference", lambda _: "oauth")
    requests = []

    def handler(request):
        requests.append(request)
        assert request.headers["authorization"] == "Bearer grok-secret"
        if request.url.host == "auth.x.ai":
            assert request.url.path == "/oauth2/userinfo"
            return httpx.Response(200, json={"sub": "account-grok"})
        assert request.url.host == "cli-chat-proxy.grok.com"
        assert request.headers["x-userid"] == "account-grok"
        assert request.headers["x-xai-token-auth"] == "xai-grok-cli"
        if request.url.path.endswith("/billing"):
            assert request.url.params["format"] == "credits"
            return httpx.Response(200, json={"config": {
                "creditUsagePercent": 132.5,
                "currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY", "end": "2026-12-20T12:00:00Z"},
                "productUsage": [{"product": "PRODUCT_GROK_BUILD", "usagePercent": 22.3}],
                "prepaidBalance": {"val": "-1200"}, "onDemandUsed": {}, "onDemandCap": {"val": 2500},
            }})
        return httpx.Response(200, json={"subscription_tier_display": "SuperGrok Heavy", "on_demand_enabled": False})

    async def run():
        result = await QuotaService(transport=httpx.MockTransport(handler)).get("grok")
        assert result.windows[0].label == "Weekly allowance"
        assert result.windows[0].used_percent == 132.5
        assert result.windows[0].resets_at is not None
        assert result.details.plan == "SuperGrok Heavy"
        assert result.details.products[0].name == "Grok Build"
        assert result.details.products[0].percent == 22.3
        assert result.details.prepaid_usd == 12
        assert result.details.on_demand_used_usd == 0
        assert result.details.on_demand_cap_usd == 25
        assert result.details.on_demand_enabled is False
        assert len(requests) == 3

    asyncio.run(run())


def test_grok_team_redirect_and_key_only_never_request_subscription(monkeypatch):
    token = OAuthToken(access_token="team-token", account_id="team-1")
    monkeypatch.setattr("core_ai.quota.load_token", lambda _: token)
    monkeypatch.setattr("core_ai.quota.load_valid_token", lambda _: token)
    monkeypatch.setattr("core_ai.quota.provider_auth_preference", lambda _: "oauth")
    calls = []

    def handler(request):
        calls.append(request)
        assert request.headers["x-userid"] == "team-1"
        if request.url.path.endswith("/billing"):
            return httpx.Response(403)
        return httpx.Response(200, json={"usage_billing_redirect_url": "https://console.x.ai/team/usage"})

    async def run():
        service = QuotaService(transport=httpx.MockTransport(handler))
        result = await service.get("grok")
        assert not result.windows
        assert "team" in result.message
        assert result.details.dashboard_url == "https://console.x.ai/team/usage"
        monkeypatch.setattr("core_ai.quota.provider_auth_preference", lambda _: "key")
        monkeypatch.setenv("XAI_API_KEY", "key-only")
        assert (await service.get("grok")).details is None
        monkeypatch.setenv("OPENAI_API_KEY", "key-only")
        assert (await service.get("openai")).details is None
        assert len(calls) == 2

    asyncio.run(run())


def test_grok_legacy_usage_and_missing_data():
    from core_ai.quota import parse_grok
    from core_ai.quota_details import parse_grok_details, parse_codex_activity, parse_codex_breakdown

    old = {"config": {"monthlyLimit": {"val": "10000"}, "used": {"val": 2500}}}
    assert parse_grok(old)[0].used_percent == 25
    assert parse_grok({"config": {"currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY"}}})[0].used_percent == 0
    assert parse_grok({"config": {"creditUsagePercent": float("nan")}}) == ()
    assert parse_grok({"config": None}) == ()
    assert parse_grok_details({}, {"usage_billing_redirect_url": "javascript:bad"}).dashboard_url == ""
    assert parse_grok_details({"config": {"prepaidBalance": {"val": True}}}, {}).prepaid_usd is None
    assert parse_codex_activity({"stats": {"lifetime_tokens": float("inf")}}).lifetime_tokens is None
    assert parse_codex_breakdown({"data": [{"date": "not-a-date", "models": []}]}) == ()


def test_oversize_and_redirect_responses_are_not_followed(monkeypatch):
    token = OAuthToken(access_token="secret")
    monkeypatch.setattr("core_ai.quota.load_token", lambda _: token)
    monkeypatch.setattr("core_ai.quota.load_valid_token", lambda _: token)
    monkeypatch.setattr("core_ai.quota.provider_auth_preference", lambda _: "oauth")
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.path.endswith("/usage"):
            return httpx.Response(200, content=b"x" * (1024 * 1024 + 1))
        return httpx.Response(302, headers={"Location": "https://example.com/"})

    async def run():
        result = await QuotaService(transport=httpx.MockTransport(handler)).get("openai")
        assert not result.windows
        assert result.message
        assert len(calls) == 3
        assert all(request.url.host == "chatgpt.com" for request in calls)

    asyncio.run(run())
