# symphony-code

Run an AI coding agent in your terminal, or import the coding-agent API from the Symphony workspace. Package import name: `coding_agent`.

[Current PyPI release](https://pypi.org/project/symphony-code/) · [Documentation](https://symphony.sarchauhan.dev/docs/)

```sh
python -m pip install symphony-code
symphony --workspace /path/to/project
```

To run the current `main` branch instead of the published release, clone the repository, run `uv sync`, then `uv run --package symphony-code symphony --workspace /path/to/project`.

`symphony`, `symphony-code`, and `coding-agent-tui` are aliases for the same terminal application. Configure a provider on first launch, or set credentials beforehand. See the [installation guide](https://github.com/Sarthakischauhan/symphony/blob/main/docs/user-guide.md#install-symphony) and [quickstart](https://github.com/Sarthakischauhan/symphony/blob/main/docs/user-guide.md#your-first-coding-task).

## Connect an ACP editor

From a trusted directory run `symphony acp --setup` in a terminal. Choose a provider
and finish setup. This uses the same saved configuration as the terminal app.
A successful exit means a provider is configured. The first model request checks access.

Set your Agent Client Protocol editor's command to `symphony` and arguments to
`["acp"]`. Clients supporting terminal authentication can append `--setup`
in a separate terminal. Keep the normal command on stdio and reconnect after setup.
Never paste a provider key into editor arguments or JSON-RPC messages.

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

- [Terminal UI and controls](https://github.com/Sarthakischauhan/symphony/blob/main/docs/user-guide.md#use-the-terminal-interface)
- [Configuration and approvals](https://github.com/Sarthakischauhan/symphony/blob/main/docs/user-guide.md#configure-symphony-code)
- [Tools and workspace access](https://github.com/Sarthakischauhan/symphony/blob/main/docs/user-guide.md#workspace-tools)
- [Sessions and resume](https://github.com/Sarthakischauhan/symphony/blob/main/docs/user-guide.md#sessions)
- [Package API guide](https://github.com/Sarthakischauhan/symphony/blob/main/docs/developer-guide.md#symphony-code)

**Safety:** tools run with the current user's permissions; approval prompts do not sandbox commands or restrict paths. Read the [security policy](https://github.com/Sarthakischauhan/symphony/blob/main/SECURITY.md) before use.

### Browser interface

Run `symphony web --workspace /path/to/project` to launch Symphony Web. Installed
wheels include the React frontend; Node.js is not needed by end users. See the
[Web guide](https://github.com/Sarthakischauhan/symphony/blob/main/docs/developer-guide.md#symphony-web) for development and security details.
