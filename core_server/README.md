# core-server

A FastAPI service for creating harness runs and streaming their events over Server-Sent Events (SSE). Import the application from `core_server`. The distribution is named `symphony-server`; its Python import is `core_server` and its CLI is `core-server`.

## Run from the repository

```sh
uv sync
uv run --package symphony-server core-server
```

The default bind address is `127.0.0.1:8000`. `core-server --version` prints the installed version, and `--cors ORIGIN` (repeatable) allows a browser origin; none is allowed by default. Do not expose the service to an untrusted network without adding authentication; the server has no built-in authentication. See [SECURITY.md](../SECURITY.md).

## Keep runs across restarts

Add `--database PATH` to store runs in SQLite. After a crash or a restart, unfinished runs continue from their last saved step. This also enables scheduled starts, timers and signals from outside systems. See [durable runs](../docs/developer-guide.md#durable-runs).

## Continue

- [Server guide](../docs/developer-guide.md#core-server): endpoints, run lifecycle, sessions, and request policy.
- [`openapi.json`](openapi.json): the HTTP API. Regenerate it with `uv run python core_server/scripts/generate_openapi.py`; CI fails when it is stale.
- [CLI reference](../docs/reference.md#core-server)
- [Harness events](../docs/developer-guide.md#control-plane-events-overview)
- [Source installation](../docs/user-guide.md#install-symphony)
