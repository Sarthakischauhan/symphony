from __future__ import annotations

import pytest
from coding_agent.web.routes import workspace
from core_ai.quota import QuotaResult, QuotaWindow
from core_ai.quota_details import SubscriptionDetails


def test_provider_usage_serializes_subscription_details_without_email(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workspace, "provider_api_key", lambda _spec: None)
    monkeypatch.setattr(workspace, "provider_auth_preference", lambda _spec: "auto")
    result = QuotaResult(
        "openai",
        (QuotaWindow("Codex · 5 hour", 30),),
        details=SubscriptionDetails(plan="Plus"),
    )
    payload = workspace._serialize_provider_usage("openai", result)
    assert payload["plan"] == "Plus"
    assert payload["email"] == ""
    assert payload["windows"][0]["used_percent"] == 30
