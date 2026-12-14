# Working in this repository

Guidance for coding agents (and humans) making changes to Symphony.

## What this is

A [uv](https://docs.astral.sh/uv/) workspace of five Python packages. Names
differ by layer on purpose; use the right one for the context you are in:

| Workspace directory | Import | Workspace command |
| --- | --- | --- |
| `core_ai/` | `core_ai` | — |
| `core_harness/` | `core_harness` | — |
| `coding_agent/` | `coding_agent` | `symphony` (`symphony-code`, `coding-agent-tui` aliases) |
| `core_server/` | `core_server` | `core-server` |
| `browser_agent/` | `browser_agent` | `symphony-browser` |

`symphony-core`, `symphony-harness`, and `symphony-code` 0.0.1 are on PyPI.
The server distribution is named `symphony-server` (import `core_server`), and
`symphony-browser` is not published. See the
[installation guide](docs/user-guide.md#install-symphony). Do not document a
newer PyPI release until it has actually been uploaded.

Dependency direction is strictly `core_ai` → `core_harness` → `coding_agent` /
`core_server` / `browser_agent`. The harness must stay product-agnostic: anything that knows
about files, shells, TUIs, or session files belongs in `coding_agent`, not
`core_harness`.

## Commands

```sh
uv sync --all-packages     # install all workspace packages + dev tools (locked)
uv run pytest              # every suite; or pass a package's tests/ dir
uv run ruff check .        # lint; CI runs exactly this
uv run pytest -m "not slow" -n auto   # fast parallel subset; CI runs everything
git config core.hooksPath .githooks   # enable the conventional commit message hook
uv build --package symphony-core -o dist   # same build CI and releases run
uv run --package symphony-code symphony    # launch the TUI (local server + native client)
cd coding_agent/native-tui && npm ci && npm test && npm run build   # the native client (Node 24+)
```

`symphony` serves the agent to the native client in `coding_agent/native-tui`, which is the terminal
interface: new terminal features and look changes go there. The Textual interface
(`symphony --classic`) is frozen as a fallback. Keep it working when events or the harness change, but
do not add features to it or change its look to follow the client. The server still lays out tool
bodies and modal screens with Textual's widgets (`web/terminal.py`, `web/screens.py`), so those
widgets keep changing when the native client needs them to.

Tests do not need provider keys. Keep it that way: mock providers, never call
a live API from a test. Commit subjects must use Conventional Commits, for example
`fix(memory): handle empty capture`; PR CI checks every non-merge commit. Merge
commits are exempt from the check; still prefer a conventional `chore(merge): ...`
subject, or rebase onto the base branch.

## Conventions

- One tool per file under `coding_agent/src/coding_agent/tools/`, subclassing
  `WorkspaceTool`. Relative paths start at the working directory; absolute
  and `~` paths are allowed. There is no path jail. Do not describe this as
  a sandbox.
- UIs consume control-plane events; they never scrape stdout. If you add or
  rename a harness event, update `ControlPlaneEventType` in
  `core_harness/src/core_harness/types.py` **and** the event catalog in
  `docs/developer-guide.md`.
- Import what you use from the module that defines it. Package `__init__`
  files stay empty (only `core_harness`, `core_server` and the top-level
  `coding_agent` export a public API).
- `core_ai/src/core_ai/models/generated.py` is a generated snapshot. Do not
  edit it by hand and do not make anything regenerate it on install or build.
  Refresh it deliberately with `cd core_ai && uv run python scripts/generate_models.py`
  and commit the result.
- Approval prompts, `bash` execution, and subagent spawning form the trust
  model of `symphony-code`. Changes there are behavioural, not cosmetic;
  discuss them before making them and update `SECURITY.md` if the guarantees
  change.
- Docs describe what is in the tree today. Roadmap items go in `plan.md`
  under "Open backlog", not into README feature tables.
- Lint rules are the correctness-only ruff set in the root `pyproject.toml`.
  Fix violations rather than adding ignores.

## Where things are documented

- `README.md` — project overview and source-install path
- `docs/` — canonical user, package, developer, and reference guides; start at `docs/README.md`
- `<package>/README.md` — concise package entry points that link to the canonical guides; keep release instructions accurate
- `plan.md` — current implementation status and open backlog
- `SECURITY.md` — vulnerability reporting and the current trust model
