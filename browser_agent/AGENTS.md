# browser_agent

## What & why

Workspace-only browser consumer built on `core_harness` and Playwright (`symphony-browser`). Depends only on `core_harness` and `core_ai` (`tests/test_architecture.py` enforces this).

## How

- Fast check: `uv run pytest browser_agent/tests -n auto`

## Invariants

- Enforce HTTP(S)-only navigation (`urls.py`), treat all page content as untrusted data, and keep password/secret redaction in `page/snapshot.py` and `page/render.py`.
- Keep browser decisions, DOM snapshots, and Playwright process ownership in `page/` and `playwright/` — never push them into `core_harness`.
- Keep `src/browser_agent/session.py` re-exports intact if referenced by public docs.

<important if="you are changing browser navigation policy, snapshot JS, or Playwright lifecycle">
Read `docs/developer-guide.md#symphony-browser`, `SECURITY.md`, and `browser_agent/README.md`.
</important>
