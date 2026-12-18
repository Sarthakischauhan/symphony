# Symphony

## What & why

A [uv](https://docs.astral.sh/uv/) workspace of five Python packages separated so provider adapters and the agent loop stay product-agnostic:

| Directory | Import | Command |
| --- | --- | --- |
| `core_ai/` | `core_ai` | — |
| `core_harness/` | `core_harness` | — |
| `coding_agent/` | `coding_agent` | `symphony` (`symphony-code`, `coding-agent-tui`) |
| `core_server/` | `core_server` | `core-server` |
| `browser_agent/` | `browser_agent` | `symphony-browser` |

Dependency direction is strictly `core_ai` → `core_harness` → products (`tests/test_architecture.py` enforces this). Files, shells, TUIs, HTTP/SSE, and session storage stay out of `core_harness`.

## How

- Run `uv run pytest -n auto` and `uv run ruff check .` (deterministic backpressure; never call live provider APIs in tests).
- Use Conventional Commits (`fix(memory): ...`); CI checks every non-merge commit.

## Standing principles

- **Fix root causes:** Trace failures to the first wrong decision. Never hide an illegal state with a guard, retry, or swallowed error; fix every instance of the pattern.
- **Prove it works:** Verify against the real artifact (run the test/feature, read actual output, inspect the diff) — never infer from proxies or "it compiles".
- **No comments or docstrings:** Types, names, tests, and docs carry the contract. If a workaround needs a comment to justify it, fix the code. Do not touch existing comments unless the task changes that line.

## Progressive disclosure

Read only what the task needs:

<important if="you are editing a specific package">
Read `<package>/AGENTS.md` first for package-local boundaries and doc anchors.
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

Canonical docs: `docs/README.md`, `SECURITY.md`, `plan.md`, `<package>/README.md`.
