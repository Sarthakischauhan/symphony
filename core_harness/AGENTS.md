# core_harness

## What & why

Product-agnostic agent loop, parallel tool runner, compaction, inbox, child-agent lifecycle, and control-plane events (`symphony-harness`). Depends only on `core_ai` (`tests/test_architecture.py` enforces this).

## How

- Fast check: `uv run pytest core_harness/tests -n auto`

## Invariants

- Never import or hardcode product concepts: files, shells (`bash`), SQLite paths, TUIs, HTTP/SSE, or session layouts belong in consumers.
- Keep `src/core_harness/__init__.py` `__all__` as the stable public surface.
- Keep `ControlPlaneEventType` in `src/core_harness/events.py` limited to harness-owned lifecycle events; product-only event enums live in the consumer.

<important if="you are adding or renaming a control-plane event or changing loop hooks">
Update `ControlPlaneEventType` in `src/core_harness/events.py` and the catalog in `docs/developer-guide.md#harness-events`. Also see `docs/developer-guide.md#symphony-harness` and `core_harness/README.md`.
</important>
