# Project status and roadmap

This file is the maintainer's snapshot of what exists and what remains. It is not an installation guide: run Symphony from the repository workspace using the [installation guide](docs/user-guide.md#install-symphony). Package release availability is stated in the package guides and should be checked there before installing.

## Current system

Symphony is a Python workspace with replaceable model providers, a reusable agent loop, and separate consumers. Its primary entry point is Symphony Code, a terminal coding agent. The harness can also be consumed by the HTTP server. Browser verification is a coding-agent plugin.

| Workspace component | Import | Workspace command | Responsibility |
| --- | --- | --- | --- |
| `core_ai/` | `core_ai` | — | Providers, model catalog, shared stream types |
| `core_harness/` | `core_harness` | — | Agent loop, tools, events, limits, extensions |
| `coding_agent/` | `coding_agent` | `symphony` | Coding tools, approvals, sessions, terminal UI |
| `core_server/` | `core_server` | `core-server` | HTTP/SSE interface |

`symphony-core`, `symphony-harness`, and `symphony-code` 0.0.1 are published on PyPI. This checkout can be ahead of that release. `core-server` is prepared for its first PyPI release, 0.0.1, but not uploaded yet.

## Design constraints

- Keep provider-specific behavior behind the `core_ai` contracts.
- Keep workspace, terminal, and coding-product assumptions out of `core_harness`.
- Drive UIs and transports from typed events, not scraped stdout.
- Make tool capabilities and trust boundaries explicit; approval is not sandboxing.
- Document shipped behavior separately from proposals and backlog.

See [Architecture](docs/developer-guide.md#architecture), [Security](SECURITY.md), and [Contributing](AGENTS.md) for maintained guidance.

## Backlog

The following are directions, not promises or currently shipped behavior. Confirm with maintainers before taking on an item.

- Publish and document supported packages on PyPI; add tested versioned install instructions when that happens.
- Improve usability and operational tooling for long-running and unattended agent sessions.
- Continue evaluating provider compatibility and catalog refresh workflows.
- Session inbox: let Symphony Web, stdio and ACP host automatic runs (today only the TUI serves the inbox; other hosts deliver results at the next run). Decide whether a reopened session should continue automatically on results that arrived before it was closed, and whether idle user messages should also be stored in the inbox.
- Steering: serve the session inbox from Symphony Web with a steer route and a visible queue, and let slash commands wait in the TUI queue.
- MCP follow-ups: load `mcpServers` from enabled plugins and ACP `session/new` (behind an explicit trust step); expose server resources and prompts; follow `tools/list_changed` over the 2026 `subscriptions/listen` stream as well as the legacy notification; render the `mcp_status` event and MCP call cards in Symphony Web and the native `tui` client (#243).
- Symphony Web: if the chat SDK adds adapter subscriptions and mid-run widget answers, move to the full `Chat` component. The composer props and token-driven widget chrome from chat-sdk#34 are already in use.

Update this page when a concrete roadmap item is selected; detailed implementation plans belong with the associated work, not in the user documentation.
