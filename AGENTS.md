# Symphony

## What & why

A [uv](https://docs.astral.sh/uv/) workspace of four Python packages separated so provider adapters and the agent loop stay product-agnostic:

| Directory | Import | Command |
| --- | --- | --- |
| `core_ai/` | `core_ai` | — |
| `core_harness/` | `core_harness` | — |
| `coding_agent/` | `coding_agent` | `symphony` (`symphony-code`, `coding-agent-tui`) |
| `core_server/` | `core_server` | `core-server` |

Dependency direction is strictly `core_ai` -> `core_harness` -> products (`tests/test_architecture.py` enforces this). Files, shells, TUIs, HTTP/SSE, and session storage stay out of `core_harness`; the MCP client (`core_harness/mcp_client`) is the one exception.

## How

- Run `uv run pytest -n auto` and `uv run ruff check .` (never call live provider APIs in tests).
- Use Conventional Commits (`fix(memory): ...`); CI checks every non-merge commit.
- Fix root causes rather than adding guards or retries, and verify against the real artifact.

## Progressive disclosure

Read only what the current task needs:

<important if="you are editing a specific package">
Read `<package>/README.md` first for package-local boundaries and doc anchors.
</important>

<important if="you are running builds, releases, or workspace checks">
Read `.agents/skills/repo-commands/SKILL.md` or `.agents/skills/publishing/SKILL.md`.
</important>

<important if="you are adding tools, events, modules, or refactoring code">
Read `.agents/skills/repo-conventions/SKILL.md`.
</important>

<important if="you are opening a PR or verifying a TUI workflow">
Read `.agents/skills/write-pull-requests/SKILL.md` or `.agents/skills/symphony-tui-e2e/SKILL.md`.
</important>

Docs: `docs/README.md`, `SECURITY.md`, and `<package>/README.md`.
