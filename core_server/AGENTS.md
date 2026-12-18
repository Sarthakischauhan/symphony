# core_server

## What & why

HTTP and SSE adapter exposing `core_harness` runs (`symphony-server`). Depends only on `core_harness` and `core_ai` (`tests/test_architecture.py` enforces this).

## How

- Fast check: `uv run pytest core_server/tests -n auto`
- Schema check: `uv run python core_server/scripts/generate_openapi.py --check`

## Invariants

- No built-in authentication: never add product tools or bind publicly without an explicit auth boundary.
- Keep HTTP run state (`runs/`), SSE framing (`sse.py`), middleware (`middleware.py`), and `/models` catalog (`catalog.py`) in this package — never push them into `core_harness`.

<important if="you are changing routes, request/response models, or SSE payloads">
Regenerate and verify `core_server/openapi.json` via `core_server/scripts/generate_openapi.py`. Read `docs/developer-guide.md#core-server` and `core_server/README.md`.
</important>
