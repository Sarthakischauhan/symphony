# Generative UI verification

## Reproduce the end-to-end tests

Install the workspace and native client dependencies (`uv sync --all-packages` and `cd coding_agent/native-tui && npm ci`). From the repository root:

```sh
uv run pytest -q coding_agent/tests/web/test_generate_ui_native_e2e.py
```

The tests start a real loopback Symphony server (serving the terminal client, so `generate_ui` is offered) and the native client in a 120×40 pseudo-terminal with isolated HOME. A scripted provider calls `generate_ui`. No live provider or credentials are used. The tests skip if Node 24+ or native dependencies are unavailable.

- Waiting interface: an Input and a Slider bound to state, and a Submit button that runs `exit`. The test types `checkout`, moves the slider from 3 to 4, presses Submit, and asserts that the provider receives `{"result": "submit", "state": {"service": "checkout", "replicas": 4}}` as the tool result.
- Live interface: a `Panel` component around a Stat whose value is `{"$calc": "${{replicas * 38}}/mo"}`, a Slider, a Segmented control and an Apply button that runs `send`. The test moves into the card with Ctrl+O, slides to 5 (the Stat reads `$190/mo`), picks EU, presses Apply, and asserts that the provider receives the user message `[ui tuner] apply {"replicas":5,"region":"eu"}`.

For manual testing, start `symphony` and ask the agent to use `generate_ui` for a form, a dashboard, or a live control panel with an id. Tab moves between parts, ←/→ adjust a slider, rating or segmented control, Space and Enter press, Esc returns to the composer, and Ctrl+O moves into the newest live card. In classic mode a waiting card is asked as a text question. A card does not approve or execute any action.

## Results

- End-to-end PTY tests: 2 passed, three runs in a row.
- Tool, catalog and addon tests (`coding_agent/tests/test_generate_ui.py`): 9 passed; classic TUI fallback (`test_tui.py -k generate_ui`): 2 passed.
- Native client tests: 11 passed (`npm test`); `npm run build` passed with scriptc warnings.
- Scenario run of the compiled client against a scripted OpenAI-compatible model: 17 interfaces, all passing — status, table, chart, Markdown, tabs, a waiting choice (keyboard and mouse), a waiting form, live todo state, diff, canvas, hex colors dropped, a waiting dialog, Symphony's display parts with the Metric component, a live tuner (Slider, Segmented, Toggle, `$calc`, `send`), the same id redrawn in place keeping the user's values, a waiting Confirm component, and remove; then a resumed session redraws every card.
- `uv run ruff check .`: passed. `uv run pytest -n auto`: all passed except three tests that fail the same way without this change (`test_chromium_page_from_harness_tool_calls`, `test_snapshot_never_contains_a_secret_value`, `test_no_proxy_settings_use_the_pool`; they need a browser or no proxy).

No live model account was used. Interfaces are structured data, not executable code, and are not an authorization or approval mechanism.
