# coding_agent

## What & why

Product layer for workspace tools, approvals, persistence, skills/plugins, stdio/ACP protocols, Web, and TUI (`symphony-code`). Imports `core_harness` and `core_ai` (and `core_server` under `web/`).

## How

- Fast check: `uv run pytest coding_agent/tests -n auto`
- Static guards: `uv run pytest tests/test_architecture.py coding_agent/tests/test_tui_typed_access.py` (no `getattr`/`hasattr`, tools only in `tools/`, addons never ship tools).

## Invariants

- UIs consume control-plane events and never scrape stdout.
- One tool per file under `src/coding_agent/tools/` subclassing `WorkspaceTool`. Relative paths start at the workspace; absolute and `~` paths are allowed — there is no path jail and approval is not a sandbox.
- Shared command/extension logic stays in `commands/` and `extensions/`; only terminal UI behavior belongs in `tui/`.

<important if="you are changing approvals, bash execution, subagent spawning, or TUI/Web flows">
Read `SECURITY.md`, `docs/developer-guide.md#symphony-code`, and `docs/developer-guide.md#symphony-web`. For interactive TUI verification, read `.agents/skills/symphony-tui-e2e/SKILL.md`.
</important>
