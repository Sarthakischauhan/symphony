"""``model_settings`` in ``config.json`` reaches the provider."""

from __future__ import annotations

import asyncio
from pathlib import Path

from coding_agent.config.config import ensure_spawn_settings
from core_ai.types import ModelSettings
from scripted_registry import ScriptedRegistry

from coding_agent import CodingAgent


class RecordingRegistry(ScriptedRegistry):
    settings: ModelSettings | None = None

    async def stream(self, model_id, messages, tools=None, **kwargs):
        self.settings = kwargs.get("settings", self.settings)
        async for event in super().stream(model_id, messages, tools, **kwargs):
            yield event


def test_configured_model_settings_are_sent(tmp_path: Path) -> None:
    config = ensure_spawn_settings(tmp_path, overrides={
        "learning": {"enabled": False},
        "model_settings": {"temperature": 0.2, "cache_ttl": "1h"},
    })
    registry = RecordingRegistry({})
    agent = CodingAgent(
        registry=registry, model_id="fake:test-model", workspace=tmp_path, config=config,  # type: ignore[arg-type]
    )

    async def scenario() -> None:
        try:
            await agent.run("hello")
        finally:
            await agent.shutdown()

    asyncio.run(scenario())

    assert registry.settings == ModelSettings(temperature=0.2, cache_ttl="1h")
