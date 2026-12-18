# Documentation

Symphony is a Python workspace for building and running AI agents. `symphony-core`, `symphony-harness` and `symphony-code` are on PyPI; the server distribution is `symphony-server` (import `core_server`), and `symphony-browser` runs from a source checkout.

| Guide | What it covers |
| --- | --- |
| [User guide](user-guide.md) | [Installation](user-guide.md#install-symphony), [a first task](user-guide.md#your-first-coding-task), [the TUI](user-guide.md#use-the-terminal-interface), [configuration](user-guide.md#configure-symphony-code), [sessions](user-guide.md#sessions), [tools](user-guide.md#workspace-tools), [themes](user-guide.md#themes), [plugins](user-guide.md#plugins) and [learning](user-guide.md#learning-and-memory) |
| [Reference](reference.md) | [CLI](reference.md#command-line-reference), [slash commands](reference.md#slash-commands), [environment variables](reference.md#environment-variables), the [stdio protocol](reference.md#stdio-protocol) and the [ACP host](reference.md#agent-client-protocol-host) |
| [Developer guide](developer-guide.md) | [Architecture](developer-guide.md#architecture), each package, [extending the harness](developer-guide.md#extend-the-harness), [user addons](developer-guide.md#user-addons), the [event catalog](developer-guide.md#harness-events), [Symphony Web](developer-guide.md#symphony-web) and [publishing](developer-guide.md#publishing-packages-to-pypi) |
| [Run as a server](../deploy/README.md) | A Linux machine that serves the Symphony app over a tailnet, with sandbox sessions |
| [Sandbox timings](benchmarks/sandbox.md) | What is measured and how to run it |

Contributors start at [AGENTS.md](../AGENTS.md). Security reports and the trust model are in [SECURITY.md](../SECURITY.md); release history is in [CHANGELOG.md](../CHANGELOG.md) and the roadmap in [plan.md](../plan.md).
