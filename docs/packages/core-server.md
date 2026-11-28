# core-server

A FastAPI service for creating agent runs and delivering harness events over Server-Sent Events (SSE). It uses `core_harness` and can host the coding agent. Import name: `core_server`.

**Availability:** prepared for its first PyPI release, 0.0.1, but not uploaded yet. Until it is on PyPI, start with the [source installation guide](../getting-started/installation.md).

## Start locally

```sh
uv run --package core-server core-server
```

The default bind address is `127.0.0.1:8000`. See the [CLI reference](../reference/cli.md#core-server) for host, port, model, `--cors`, and `--version`. The server has no built-in authentication; do not expose it to an untrusted network without an external auth boundary. See [Security](../../SECURITY.md).

## Embed the application

The application factory can be mounted in an existing ASGI app:

```python
from fastapi import FastAPI
from core_server import build_config, create_app

app = FastAPI()
app.mount("/agent", create_app(build_config()))
```

Configure server model and request policy through the documented environment and application settings. The server streams the harness event contract; see [Control-plane events](../developer-guide/events.md).

## Runs

`POST /runs` returns `202` with the run id and its `events_url`. `GET /runs/{id}/events` replays the run's events and follows it (SSE ids are `<run_id>:<ordinal>`; resume with `Last-Event-ID` or `?after=`). `POST /runs/{id}/cancel` cancels the run's task.

The built-in in-process backend is also a `RunControl`, which adds two routes for a live run:

- `POST /runs/{id}/answer` with `{"request_id", "value"}` answers the `question_asked` event with that `request_id`. It returns `204`, or `409` when no open question has that id (stale or already answered); an unknown run is `404`. Questions wait for this answer instead of taking their default.
- `POST /runs/{id}/interrupt` stops the active turn through the harness `Interrupt` op, which ends the run with `run_cancelled`. A run still queued behind its session is cancelled instead. It returns `{"interrupted": false}` once the run has finished.

A custom `RunBackend` that does not implement `RunControl` keeps only the routes above them. The run manager keeps the 1024 most recently finished runs (`RunManager(max_finished_runs=...)`); older ones return `404`. The full API is in [`core_server/openapi.json`](../../core_server/openapi.json).

For endpoint details, session ownership, add-ons, and request policy, see the [core-server package README](../../core_server/README.md).
