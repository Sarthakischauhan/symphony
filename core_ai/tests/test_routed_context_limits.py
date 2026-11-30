"""Claude reached through a router gets a context window: from the router's own
listing, or else from the catalog entry the routed ``creator/model`` id names.

Hermetic: the listings come from ``httpx.MockTransport`` and the catalog entry
is registered by the test.
"""

from __future__ import annotations

import httpx
import pytest

from core_ai.models import ModelInfo, get_model, register_model, unregister_model
from core_ai.providers import openrouter, vercel
from core_ai.providers.defaults import build_default_registry
from core_ai.providers.listing import ListedModel, upstream_context_limit, with_context_limits

LISTED_WINDOW = 1_000_000
CATALOG_WINDOW = 200_000


def _listing(payload: dict) -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(200, json=payload))


@pytest.fixture
def catalog_claude():
    """A direct-provider catalog entry, as models.dev would register it."""
    model = ModelInfo(id="claude-routed-test", provider="anthropic", api="messages", context_limit=CATALOG_WINDOW)
    register_model(model)
    yield model
    unregister_model("anthropic", model.id)


def test_openrouter_claude_takes_the_context_length_its_listing_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    routed = "anthropic/claude-routed-test-4.5"
    transport = _listing({"data": [{"id": routed, "context_length": LISTED_WINDOW}]})
    discover = openrouter.discover_openrouter_models
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    monkeypatch.setenv("OPENROUTER_MODEL", routed)
    monkeypatch.setattr(
        openrouter,
        "discover_openrouter_models",
        lambda base_url, *, api_key: discover(base_url, api_key=api_key, transport=transport),
    )
    try:
        build_default_registry()
        model = get_model("openrouter", routed)
        assert model is not None and model.context_limit == LISTED_WINDOW
    finally:
        unregister_model("openrouter", routed)


def test_vercel_claude_without_a_listed_window_takes_the_upstream_catalog_window(
    monkeypatch: pytest.MonkeyPatch, catalog_claude: ModelInfo
) -> None:
    routed = f"anthropic/{catalog_claude.id}"
    transport = _listing({"data": [{"id": routed, "type": "language"}]})
    discover = vercel.discover_vercel_models
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "gw-key")
    monkeypatch.setenv("VERCEL_MODEL", routed)
    monkeypatch.setattr(
        vercel,
        "discover_vercel_models",
        lambda base_url, *, api_key: discover(base_url, api_key=api_key, transport=transport),
    )
    try:
        build_default_registry()
        model = get_model("vercel", routed)
        assert model is not None and model.context_limit == CATALOG_WINDOW
    finally:
        unregister_model("vercel", routed)


def test_vercel_listing_reports_context_window() -> None:
    payload = {"data": [{"id": "anthropic/claude-x", "context_window": LISTED_WINDOW}, {"id": "openai/tts", "type": "speech"}]}
    assert with_context_limits(["anthropic/claude-x"], payload) == [ListedModel("anthropic/claude-x", LISTED_WINDOW)]


def test_listing_ignores_windows_that_are_not_positive_integers() -> None:
    payload = {"data": [{"id": "a/b", "context_length": "1000"}, {"id": "c/d", "context_window": 0}, {"id": "e/f", "context_length": True}]}
    assert with_context_limits(["a/b", "c/d", "e/f"], payload) == [ListedModel("a/b"), ListedModel("c/d"), ListedModel("e/f")]


def test_upstream_lookup_needs_an_exact_creator_and_model(catalog_claude: ModelInfo) -> None:
    assert upstream_context_limit(f"anthropic/{catalog_claude.id}") == CATALOG_WINDOW
    assert upstream_context_limit(f"anthropic/{catalog_claude.id}-other") is None
    assert upstream_context_limit(f"unknown-creator/{catalog_claude.id}") is None
    assert upstream_context_limit(catalog_claude.id) is None
