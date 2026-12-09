# Generative UI verification

## Reproduce the end-to-end test

Install the workspace and native client dependencies (`uv sync --all-packages` and `cd coding_agent/native-tui && npm ci`). From the repository root:

```sh
uv run pytest -q coding_agent/tests/web/test_generative_ui_native_e2e.py
```

The test starts a real loopback Symphony server and native client in a 120×40 pseudo-terminal with isolated HOME. A scripted provider calls `generative_ui`; the test types `checkout`, changes the replicas slider from 3 to 4, submits the form, and asserts that the provider receives `{"values": {"service": "checkout", "replicas": 4}}` as the tool result. No live provider or credentials are used. The test skips if Node 24+ or native dependencies are unavailable.

For manual testing, start `symphony` and ask the agent to use `generative_ui` to create a form with a text field and a bounded slider. Use ↑/↓ or Tab to select fields, ←/→ to change a slider or option, Space to toggle, Ctrl+Enter to submit, and Esc to cancel. Terminal support for modified Enter varies. In classic mode, enter a JSON object as prompted. The form does not approve or execute any action.

## Results

- End-to-end PTY and tool tests: 9 passed (`uv run pytest -q coding_agent/tests/web/test_generative_ui_native_e2e.py coding_agent/tests/test_generative_ui.py`).
- Classic TUI and tool targeted checks: 10 passed (`uv run pytest -q coding_agent/tests/test_tui.py -k generative_ui coding_agent/tests/test_generative_ui.py`).
- Native tests: 5 passed (`npm test`); `npm run build` passed with scriptc warnings.
- `uv run ruff check .` and `git diff --check`: passed.
- `uv run pytest -m 'not slow' -n auto`: 1580 passed, 5 skipped, 1 failed. The failure was `test_a_burst_sends_only_its_newest_lines`, unrelated to this change; its isolated rerun passed, but it failed twice in the parallel suite. The full suite is not green.

No live model account, real deployment, or mouse interaction was tested. Generated forms are structured data, not executable code, and are not an authorization or approval mechanism.
