# core_ai

## What & why

Provider adapters, content normalization, model catalog, OAuth, and voice/realtime clients (`symphony-core`). Depends on no other Symphony package (`tests/test_architecture.py` enforces this).

## How

- Fast check: `uv run pytest core_ai/tests -n auto`
- Keep `import core_ai` lazy: `uv run pytest coding_agent/tests/test_import_isolation.py`

## Invariants

- Never hand-edit `src/core_ai/models/generated.py` or `src/core_ai/voice/catalog.py`, and never regenerate them on install or build.
- Keep `oauth/` free of `providers/` imports and `voice/` free of `providers/` and `oauth/` imports.
- Keep Chat Completions (`providers/openai_chat.py`) and Responses/Codex (`providers/openai_responses.py`) separated behind `OpenAIProvider`.

<important if="you are refreshing model snapshots or changing provider adapters">
Read `docs/developer-guide.md#symphony-core` and `core_ai/README.md`. Refresh snapshots explicitly with `cd core_ai && uv run python scripts/generate_models.py`.
</important>
