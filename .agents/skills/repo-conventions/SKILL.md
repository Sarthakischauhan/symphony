---
name: repo-conventions
description: Follow Symphony's Python file shape, module boundaries, tool/event rules, and generated snapshot constraints.
---

# Repository conventions

## Architecture and contracts

- One tool per file under `coding_agent/src/coding_agent/tools/`, subclassing `WorkspaceTool`. Helpers that are not tools go in `tools/support/`. Relative paths start at the working directory; absolute and `~` paths are allowed. There is no path jail; do not describe this as a sandbox.
- `coding_agent` is layered (`system` → `permissions` → `config` → `storage` → `extensions` → `tools` → `addons` → `runtime` → `agent.py` → hosts → `cli.py`), and only `agent.py` and `cli.py` sit at its root. See "Coding agent layout" in `docs/developer-guide.md`; `tests/test_architecture.py` enforces it.
- UIs consume control-plane events; they never scrape stdout. If you add or rename a harness event, update `ControlPlaneEventType` in `core_harness/src/core_harness/events.py` and the event catalog in `docs/developer-guide.md`.
- Import what you use from the module that defines it. Internal package `__init__.py` files stay empty unless preserving a public package API (`core_harness`, `core_server`, `coding_agent`, `core_ai`).
- `core_ai/src/core_ai/models/generated.py` and `core_ai/src/core_ai/voice/catalog.py` are generated snapshots. Never edit them by hand or regenerate them on install or build. Refresh `generated.py` deliberately with `cd core_ai && uv run python scripts/generate_models.py` and commit the result.
- Approval prompts, `bash` execution, and subagent spawning form the trust model of `symphony-code`. Changes there are behavioural, not cosmetic; discuss them before making them and update `SECURITY.md` if guarantees change.
- Docs describe what is in the tree today. Do not put speculative roadmap items into README feature tables.

## Python code shape

- **File:** Order imports as `from __future__ import annotations`, standard library, third-party, then full Symphony package imports (no relative imports). Put constants next, then public types and functions, then `_private` helpers. Related classes and functions share a module; split only when a module owns two unrelated jobs.
- **Function:** One job, return values rather than mutating distant state, pass inputs as arguments, prefer module-level functions (nest only to close over a local value), prefix internal helpers with `_`.
- **Class:** Use when data and behavior stay together, when callers need a replaceable protocol, or when a linear streaming state machine reads more clearly as a small stateful parser with focused methods than as scattered module helpers. Do not use a class as a bag of unrelated functions. Construct important state in `__init__` without boolean mode flags that hide a second class.
- **Top-of-file comments only:** Only top-of-file module/file header comments (or module docstrings) are allowed. Do not add inline or mid-file comments; names, types, tests, and documentation carry the contract.
