---
name: repo-commands
description: Run Symphony workspace sync, tests, lint, builds, and commits using repository standards.
---

# Repository commands

```sh
uv sync --all-packages                      # install all workspace packages + dev tools (locked)
uv run pytest                               # every suite; or pass a package's tests/ dir
uv run pytest -n auto                       # every suite in parallel, as CI runs it
uv run pytest -m "not slow" -n auto         # fast parallel subset
uv run ruff check .                         # lint; CI runs exactly this
git config core.hooksPath .githooks         # enable the conventional commit message hook
uv build --package symphony-core -o dist    # same build CI and releases run
uv run --package symphony-code symphony     # launch the TUI
```

## Testing and commits

- Tests do not need provider keys. Mock providers; never call a live API from a test.
- Commit subjects must use Conventional Commits (e.g., `fix(memory): handle empty capture`). PR CI checks every non-merge commit.
- Merge commits are exempt from the check; prefer a conventional `chore(merge): ...` subject or rebase onto the base branch.
- Lint rules are the correctness-only ruff set in root `pyproject.toml`. Fix violations rather than adding ignores.
