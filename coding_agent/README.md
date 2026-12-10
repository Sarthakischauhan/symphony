# symphony-code

Run an AI coding agent in your terminal, or import the coding-agent API from the Symphony workspace. Package import name: `coding_agent`.

**Availability:** version 0.0.3 is on PyPI. Version 0.0.4, including session artifacts and security updates, is being prepared.

```sh
python -m pip install symphony-code
symphony --workspace /path/to/project
```

To run the current `main` branch instead of the published release, clone the repository, run `uv sync`, then `uv run --package symphony-code symphony --workspace /path/to/project`.

`symphony`, `symphony-code`, and `coding-agent-tui` are aliases for the same terminal application. Configure a provider on first launch, or set credentials beforehand. See the [installation guide](../docs/user-guide.md#install-symphony) and [quickstart](../docs/user-guide.md#your-first-coding-task).

## Generated forms in the classic terminal UI

When an agent requests a generated form, the classic TUI displays its fields and
accepts a single JSON object in the composer, keyed by field ID. Text, textarea,
select, and segmented values are strings (they use the option **value**, not its
label); number, slider, and rating values are JSON numbers (a rating is a whole
number of stars); checkboxes are `true` or `false`;
and multiselect values are arrays of option values. Omit optional fields you do
not want to supply. Slider values must match the displayed range and step. For
example: `{"name":"Ada","enabled":true,"colors":["red"]}`. Invalid submissions
stay in the composer for correction. The classic TUI does not draw a form's display
blocks; the native client draws the whole form as a card in the transcript. Live
widgets from the `widget` tool appear in the classic TUI only as a one-line notice. Generated forms are
requests for input, not tool approvals; do not enter secrets.

## Use the library

From the repository workspace:

```python
from core_ai import build_default_registry, default_model_id
from coding_agent import CodingAgent

registry = build_default_registry()
agent = CodingAgent(
    registry=registry,
    model_id=default_model_id(registry),
    workspace=".")
result = await agent.run("Fix the failing test")
print(result.output_text)
```

## Next steps

- [Terminal UI and controls](../docs/user-guide.md#use-the-terminal-interface)
- [Configuration and approvals](../docs/user-guide.md#configure-symphony-code)
- [Tools and workspace access](../docs/user-guide.md#workspace-tools)
- [Sessions and resume](../docs/user-guide.md#sessions)
- [Package API guide](../docs/developer-guide.md#symphony-code)

**Safety:** tools run with the current user's permissions; approval prompts do not sandbox commands or restrict paths. Read the [security policy](../SECURITY.md) before use.

### Browser interface

Run `symphony web --workspace /path/to/project` to launch Symphony Web. Installed
wheels include the React frontend; Node.js is not needed by end users. See the
[Web guide](../docs/developer-guide.md#symphony-web) for development and security details.
