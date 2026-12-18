# coding_agent

## What & why

Product layer for workspace tools, approvals, persistence, skills/plugins, stdio/ACP protocols, Web, and TUI (`symphony-code`). Imports `core_harness` and `core_ai` (and `core_server` under `web/`), never `browser_agent`.

## How

- Fast check: `uv run pytest coding_agent/tests -n auto`
- TUI static guard: `uv run pytest coding_agent/tests/test_tui_typed_access.py` (no `getattr`/`hasattr` under `src/coding_agent/tui/`).

## Invariants

- UIs consume control-plane events and never scrape stdout.
- One tool per file under `src/coding_agent/tools/` subclassing `WorkspaceTool`. Relative paths start at the workspace; absolute and `~` paths are allowed — there is no path jail and approval is not a sandbox.
- Workspace tools reach files and processes only through `self.executor`. Set `sandbox_ready = True` only on a tool that never touches the host's files or processes.
- Shared command/extension logic stays in `commands/` and `extensions/`; only terminal UI behavior belongs in `tui/`.

<important if="you are changing approvals, bash execution, subagent spawning, or TUI/Web flows">
Read `SECURITY.md`, `docs/developer-guide.md#symphony-code`, and `docs/developer-guide.md#symphony-web`. For interactive TUI verification, read `.agents/skills/symphony-tui-e2e/SKILL.md`.
</important>
