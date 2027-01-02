# Developer guide

## Architecture

Symphony separates provider mechanics, the reusable agent loop, and products built on the loop. Keep product assumptions out of the harness so other agents and interfaces can reuse it.

### Package boundaries

```text
core_ai ──► core_harness ──► coding_agent
                         └──► core_server

Both consumers depend on both core packages.
```

- **`core_ai`** maps provider APIs to shared model, message, and stream types.
- **`core_harness`** owns agent turns, tool dispatch, run limits, cancellation, add-on hooks, and typed events. It does not know about files, terminals, or product session layouts.
- **`coding_agent`** supplies workspace tools, approvals, sessions, learning, and the terminal interface. It is a consumer of the harness, not the harness itself.
- **`core_server`** exposes harness runs and events over HTTP/SSE.

The current checkout is a uv workspace; package purposes and guides are listed in the [docs index](README.md).

### What happens during a run

1. A product creates a harness with a registry, model id, tools, sink, and optional add-ons.
2. The harness sends the conversation to the selected provider and streams normalized events.
3. When the model requests a tool, the harness invokes registered add-on hooks and executes the callable.
4. The result joins the conversation; the loop continues until the model finishes or a run limit, cancellation, or failure ends it.
5. The harness emits terminal events. Products decide how to display, persist, or forward them.

A product can extend the loop through [add-on hooks](#extend-the-harness). Event names and payloads are described in the [event overview](#control-plane-events-overview) and [full schema catalog](#harness-events).

### Design constraints

- **Providers stay replaceable:** products consume shared message and stream contracts, not vendor response objects.
- **Tools are explicit capabilities:** a harness only receives tools its caller registers. It does not provide a sandbox or automatic approval layer.
- **Events are the interface for observers:** UIs and servers consume the stream instead of scraping console output.
- **Products own product behavior:** approvals, files, sessions, and user interaction belong in consumers/add-ons, not the generic loop.

### Coding agent layout

`coding_agent/src/coding_agent/` is layered. A package imports only from its own row or the rows above it, so there are no import cycles between packages; `tests/test_architecture.py` enforces this. Three modules sit at the root: `__init__.py` (the public API), `agent.py` and `cli.py`.

| Package, lowest first | Owns |
| --- | --- |
| `system/` | Operating-system helpers: TLS, opening a URL, process usage |
| `permissions/` | Decides whether a tool call is allowed, asked about or denied. It never prompts |
| `config/` | Settings, credentials, prompts, agent profiles and the option catalog |
| `storage/` | What is kept on disk: sessions, artifacts, inbox, memories and usage |
| `extensions/` | What users install: `skills/`, `plugins/` and `user_addons/`, plus where they are found |
| `tools/` | What the model can call, one tool per file. Helpers live in `tools/support/` |
| `addons/` | Built-in harness add-ons: `approvals.py` prompts and blocks using `permissions/`; `learning/` captures memories |
| `runtime/` | A live agent: `extensions.py` keeps tools and prompt in step with what is installed, `session.py` runs turns, spawns children and shuts down, `background_completion.py` is the small model call behind recaps and titles |
| `agent.py` | Assembly only: `CodingAgent` and `build_agent` connect the rows above |
| `commands/`, `protocols/`, `run/`, `bench/`, `web/`, `tui/` | Hosts: shell and slash commands, ACP and stdio, headless runs, benchmarks, the `symphony web` server and the terminal interface |
| `cli.py` | Routes `symphony <command>` to a host |

`web/` is the Python server; its React frontend is `coding_agent/web-ui/`. Keep `web/bundle.py`: older updaters import it.

To add something, pick the lowest row that can own it: a model capability is a tool, a run hook is an add-on, a file format is storage, and a user interface is a host. A new root module is a sign that one of these already owns the job.

### Terminal UI layout

`coding_agent/src/coding_agent/tui/` is grouped by role. Lower rows never import higher ones, and the first paint imports neither `core_harness` nor pydantic.

| Module / package | Owns |
| --- | --- |
| `theme/`, `theme.toml`, `syntax.py` | Palette, CSS, plugin themes, Rich and Pygments styles |
| `base.py`, `images.py`, `tools/`, `blocks.py`, `thinking.py`, `mermaid.py` | Base helpers, image attachments, tool labels and renderers, streamed text blocks, thinking and Mermaid renderers |
| `transcript/`, `widgets/`, `welcome.py` | Message rows, scrolling, tool-call and modal widgets, the start card |
| `process.py`, `events.py`, `sink.py`, `mcp.py`, `subagents.py` | Run process block, event presenter and UI state, Textual event sink, MCP and subagent views |
| `composer/`, `chrome/`, `screens/`, `history.py` | Prompt and menus, top bar and footer, modal/full-screen panels, session history |
| `runs.py`, `commands.py`, `app.py` | Turn and subagent mixins, slash commands, and the main Textual app |

Streaming replies and thoughts are `blocks.BlockStream` widgets. Text before the last blank line outside a code fence settles once as a cached `Block` (~1,000 chars), so only the unfinished tail repaints. Resuming shows a `TranscriptSkeleton` while `history.load_session_history` reads rows, then `TranscriptScroll.restore` mounts the newest `PAGE_ROWS` in one `batch_update` and defers older rows as `LazyRow` items until scrolled into view.

## symphony-core

Provider integrations and shared model-stream types for Symphony agents. The package imports as `core_ai`. It does not run an agent by itself.

Install from PyPI with `pip install symphony-core`, or use a checkout as described in [Install Symphony](user-guide.md#install-symphony). Import name: `core_ai`.

### Use a configured provider

```python
from core_ai import build_default_registry, default_model_id

registry = build_default_registry()
model_id = default_model_id(registry)
print(model_id)  # provider:model
```

A provider is registered when its credentials are available; local providers are opt-in. Set model credentials and defaults as described in the [environment reference](reference.md#environment-variables).

### Codex conversation continuation

Codex requests use stateless Responses calls. Symphony saves complete provider output items (including encrypted reasoning and assistant phases) alongside the canonical assistant message. The next request replays those items in the original order only if its account, model, reasoning effort, instructions, tool schemas, preceding input, and assistant content still match. When history changes or state is missing, the adapter falls back to canonical messages. Continuation data is opaque, stays in the local session archive, and is not sent to other providers or the learning extractor.

### Reasoning through model gateways

Vercel AI Gateway and OpenRouter return a turn's reasoning as `reasoning_details`. Symphony saves it with the assistant message and sends it back on later requests to the same gateway and model, because some models reason again from the start, or reject the request, without it. It is left out if the model or the assistant message changed. Like Codex continuation data, it stays in the local session archive.

### Public building blocks

- `ModelRegistry` selects a provider from `provider:model` identifiers.
- Provider adapters stream through the shared `Message` and `StreamEvent` contracts.
- `build_default_registry()` discovers supported configured providers.
- `ModelCatalog`, `ModelInfo`, `list_models()`, and `get_model()` expose the checked-in model catalog.

The catalog is a checked-in snapshot. Normal builds do not refresh it or require a network connection. Maintainer refresh instructions live with [`core_ai`](../core_ai/README.md).

To add tools and a model-driven run loop, continue to [symphony-harness](#symphony-harness).

## symphony-harness

A product-agnostic async agent loop for Python. The harness sends conversation turns to a model, runs registered tools, and emits typed events. It does not provide workspace-specific tools, a terminal UI, or a default approval policy.

Install from PyPI with `pip install symphony-harness`, which also installs `symphony-core`. Import name: `core_harness`. A source checkout is described in [Install Symphony](user-guide.md#install-symphony).

### Run a tool-enabled agent

```python
import asyncio
from core_ai import build_default_registry, default_model_id
from core_harness import CoreHarness, HarnessConfig, Tool

def read_text(path: str) -> str:
    """Read a UTF-8 text file."""
    with open(path, encoding="utf-8") as file:
        return file.read()

async def main() -> None:
    registry = build_default_registry()
    harness = CoreHarness(
        registry=registry,
        model_id=default_model_id(registry),
        system_prompt="Answer concisely. Use tools when useful.",
        config=HarnessConfig(),
        tools=[Tool(read_text)],
    )
    result = await harness.run("Summarize README.md")
    print(result.output_text)

asyncio.run(main())
```

This example deliberately exposes a read-only tool. `CoreHarness` runs the tools you register; it does not sandbox them. Add only capabilities your application is prepared to expose.

### Core concepts

- **Tools:** wrap sync or async Python callables with `Tool`; the docstring describes the tool and the annotations define its inputs. Any type Pydantic understands works (`list[int]`, `Literal`, `Optional`, models). Describe a parameter with `Annotated[str, Field(description="...")]`. Arguments are validated before the call, and a mismatch is returned to the model as a tool error. Passing `parameters=` supplies your own schema and skips validation. `Tool` also takes `timeout=` in seconds (a synchronous function with a timeout runs in a worker thread, which is abandoned rather than killed), `enabled=` as a bool or callable checked at the start of each run, and `on_error=` to turn an exception into the message the model sees.
- **Runs:** `await harness.run(...)` returns a `HarnessResult`. Its `usage` totals tokens, cache reads and writes, and `cost_usd` at catalog prices, and its `stop_reason` is `completed` unless the final response was cut short (for example `max_output_tokens` or `refusal`); supply conversation and session state when building a continuing application.
- **Events:** an `EventSink` publishes ordered lifecycle, model, tool, and context events.
- **Add-ons:** attach behavior at run, turn, and tool lifecycle hooks; the harness itself stays independent of product features.
- **Limits and cancellation:** configure bounded runs and cancel the task or submit an interrupt.

### Extend or inspect

- [Add-on hooks](#extend-the-harness)
- [Event overview](#control-plane-events-overview) · [full event catalog](#harness-events)
- [Architecture](#architecture)
- [Package API and advanced examples](../core_harness/README.md)

## symphony-code

The ready-to-run coding product built on `symphony-harness`. It combines workspace tools, approval prompts, persistent sessions, and a Textual terminal UI. The Python import is `coding_agent`; the TUI command is `symphony`.

Install from PyPI with `pip install symphony-code`, then run `symphony`. That install includes `symphony-core` and `symphony-harness`. See [Install Symphony](user-guide.md#install-symphony).

### Run a task

```sh
symphony --workspace /path/to/project
```

From a source checkout, use `uv run --package symphony-code symphony --workspace /path/to/project` instead. If no provider has been configured, first launch offers setup. The commands `symphony-code` and `coding-agent-tui` are aliases. Try a verifiable task in the [quickstart](user-guide.md#your-first-coding-task).

### Use as a library

From the repository workspace:

```python
import asyncio

from core_ai import build_default_registry, default_model_id
from coding_agent import CodingAgent

async def main() -> None:
    registry = build_default_registry()
    agent = CodingAgent(
        registry=registry,
        model_id=default_model_id(registry),
        workspace=".",
    )
    result = await agent.run("Fix the failing test")
    print(result.output_text)

asyncio.run(main())
```

The application manages provider setup, workspace tools, approval behavior, sessions, and UI. The reusable agent accepts a registry, model, and workspace; build other products directly on [symphony-harness](#symphony-harness).

### Durable coding workflows

Use a dedicated session ID for each job. Run this script once to generate a plan. Review the printed plan, then run the same script again with `REVIEW=approved` to continue. The second invocation uses the saved plan and the same agent conversation.

```python
import asyncio
import os

from coding_agent import Workflow, WorkflowPaused, build_agent


async def main():
    agent = build_agent(workspace=".", session_id="issue-18-v1")
    try:
        with Workflow(agent) as flow:
            plan = await flow.prompt("plan", "Inspect issue 18 in ISSUES.md and propose a fix. Do not edit files.")
            print(plan)
            if flow.wait("review", os.getenv("REVIEW")) == "approved":
                print(await flow.prompt("implement", "Apply the plan and run the relevant tests."))
    except WorkflowPaused as pause:
        print("Waiting for", pause.name)
    finally:
        await agent.shutdown()


asyncio.run(main())
```

- The host calls this Python API. Rerunning the script replays completed prompts and steps in order. Code outside steps runs again. A wait with no value raises `WorkflowPaused` and releases the session when the context exits. The first supplied string is saved. Your application authenticates reviewers and decides what values to accept.
- For trusted application code use `await flow.step("check", async_function, argument)`. Use JSON inputs and outputs. Step names identify operations. Give the job a new session ID if the function implementation, workspace contents or hidden inputs change. Symphony checks names, order, workspace path and explicit input hashes. It does not snapshot files.
- A crash, exception or cancellation after a step starts can leave external changes behind. On replay, `StepInterrupted` identifies that step. Inspect the effects before passing `retry="implement"` to `Workflow` to explicitly repeat it. Recovery is at step boundaries. A retry can repeat model calls or writes inside the interrupted step.
- Use local JSONL persistence and one sequential owner per session. The session's private `workflow.json` stores results and review decisions in plaintext. Keep outputs small. The host must restart or reschedule the script. Normal agent approvals still apply. Trusted callbacks run directly in the host process.

### Choose a guide

- [Daily TUI use](user-guide.md#use-the-terminal-interface) · [slash commands](reference.md#slash-commands)
- [Configuration and approvals](user-guide.md#configure-symphony-code) · [tools](user-guide.md#workspace-tools)
- [Sessions and resume](user-guide.md#sessions) · [learning](user-guide.md#learning-and-memory)
- [CLI reference](reference.md#command-line-reference) · [Security policy](../SECURITY.md)

## core-server

A FastAPI service for creating agent runs and delivering harness events over Server-Sent Events (SSE). It uses `core_harness` and can host the coding agent. Import name: `core_server`.

**Distribution:** `symphony-server`. The import is `core_server` and the CLI command is `core-server`.

### Start locally

From a Symphony source checkout, run:

```sh
uv sync
uv run --package symphony-server core-server
```

The default bind address is `127.0.0.1:8000`. See the [CLI reference](reference.md#core-server) for host, port, model, `--cors`, and `--version`. The server has no built-in authentication; do not expose it to an untrusted network without an external auth boundary. See [Security](../SECURITY.md).

### Embed the application

The application factory can be mounted in an existing ASGI app:

```python
from fastapi import FastAPI
from core_server import build_config, create_app

app = FastAPI()
app.mount("/agent", create_app(build_config()))
```

Configure server model and request policy through the documented environment and application settings. The server streams the harness event contract; see [Control-plane events](#control-plane-events-overview).

### Runs

`POST /runs` returns `202` with the run id and its `events_url`. `GET /runs/{id}/events` replays the run's events and follows it (SSE ids are `<run_id>:<ordinal>`; resume with `Last-Event-ID` or `?after=`). `POST /runs/{id}/cancel` cancels the run's task.

The built-in in-process backend is also a `RunControl`, which adds two routes for a live run:

- `POST /runs/{id}/answer` answers a `question_asked` event. Use the event's `request_id` in a JSON body such as `{"request_id": "REQUEST_ID", "value": "approved"}`. It returns `204`, or `409` when no open question has that id (stale or already answered); an unknown run is `404`. Questions wait for this answer instead of taking their default.
- `POST /runs/{id}/interrupt` stops the active turn through the harness `Interrupt` op, which ends the run with `run_cancelled`. A run still queued behind its session is cancelled instead. It returns `{"interrupted": false}` once the run has finished.

A custom `RunBackend` that does not implement `RunControl` keeps only the routes above them. The run manager keeps the 1024 most recently finished runs (`RunManager(max_finished_runs=...)`); older ones return `404`. The full API is in [`core_server/openapi.json`](../core_server/openapi.json).

### Durable runs

By default runs live in memory and end with the process. Give the server a database file to keep them:

```sh
uv run --package symphony-server core-server --database ~/.symphony/runs.db
```

```python
from core_server import DurableRunBackend, RunExecutor, SQLiteRunStorage, build_config, create_app

config = build_config()
app = create_app(config, run_backend=DurableRunBackend(RunExecutor(config), SQLiteRunStorage("runs.db")))
```

`create_app` starts the backend with the application's lifespan. When you mount the router yourself, call `await backend.start()` and `await backend.shutdown()`. The storage also holds each session's conversation, so `ServerConfig.persistence` is not used.

- **Restart.** A worker leases a run and renews the lease while it works. If the worker dies, any backend on the same storage continues the run once the lease runs out (30 seconds by default), under the same run id and event stream. A normal shutdown hands runs back at once. Several processes on one host can share a SQLite file. A worker that lost its lease can no longer write.
- **Tool calls.** Finished results are kept. A call that was running is reported to the model as interrupted, with a warning that it may have partially run. It is not repeated, unless its tool is `replay_safe`.
- **Retries.** When the provider still fails after its own retries, the run waits and tries again, up to 60 seconds apart. After 5 restarts or retries (`max_attempts`) it fails.
- **Scheduled starts.** `POST /runs` accepts `start_at`, a Unix time.
- **Timers.** The model can call `set_timer`. The run is `waiting` until then and does not use a worker.
- **Signals.** The model can call `wait_for_signal`, which returns a one-time path. A `POST` to `/signals/{token}` continues the run with the request body as its next message. The first delivery returns `{"accepted": true}`. A repeated, expired or cancelled one returns `{"accepted": false}` and does nothing.

`GET /runs/{id}` adds the `waiting` status, `attempts` and `next_run_at`. The event stream adds `run_waiting` (`waits`), `run_resumed` (`reason`: `restart`, `retry`, `signal` or `timer`) and `run_retry_scheduled` (`attempt`, `delay_seconds`, `message`). A run that goes on to wait or retry does not send a final event first.

Runs of one session start one at a time, but another run can use the session while one is waiting. Questions can only be answered through the process that is running the run. `await backend.store.prune(finished_before)` deletes old runs; nothing is deleted automatically.

#### Use another database

`DurableRunBackend` takes any `RunStorage`, so you can swap SQLite for PostgreSQL, MongoDB or something else. Adapters for SQLite and PostgreSQL are included.

PostgreSQL lets workers on several hosts share the runs. Install the extra and pass a URL:

```sh
pip install 'symphony-server[postgres]'
core-server --database postgresql://user@db.example/symphony
```

In Python, use `PostgresRunStorage(url)` from `core_server.runs.postgres`. It creates its tables in a schema named `symphony` on first use, so the user needs permission to create one; pass `schema=` to pick another. Other users of the host can see a password on the command line, so put it in `PGPASSWORD` or `~/.pgpass`.

To add another database, write an adapter. It has two methods, `transaction(work)` and `close()`. The transaction it passes to `work` reads and writes plain records: runs, events, waits and documents. Leases, retries, timers and signals are decided above it, so an adapter contains none of those rules. The full contract is in [`storage.py`](../core_server/src/core_server/runs/storage.py).

- Store each record as JSON (`run.model_dump_json()`), next to the few fields that queries use: `run_id`, `session_id`, `mid_run`, `due_at`, `created_at` and `finished_at`. New fields then need no migration.
- A transaction sees one snapshot, and two that write the same record must not both succeed. When the database reports a conflict, call `work` again. PostgreSQL's `REPEATABLE READ` is enough.
- `lock_session` must make two transactions on one session conflict. Updating a row or document per session does that.
- Workers on several hosts compare times, so keep their clocks in sync.

Run the contract tests against your adapter before you use it. The factory gets a path that names the database:

```sh
SYMPHONY_RUN_STORAGE=my_package.storage:factory uv run pytest core_server/tests/test_run_storage.py core_server/tests/test_durable_runs.py
```

[`run_storages.py`](../core_server/tests/run_storages.py) has a complete in-memory adapter to start from.

For endpoint details, session ownership, add-ons, and request policy, see the [core-server package README](../core_server/README.md).

## Browser build verification

Browser verification is a product-level plugin, not a separate agent or harness. `coding_agent/src/coding_agent/extensions/plugins/bundled_plugins/build-verify/` packages the `build-verify` skill and an addon that registers `browser` through the existing extension loader. `coding_agent/src/coding_agent/tools/browser.py` owns the typed tool contract; `coding_agent/src/coding_agent/tools/support/browser_runtime.py` owns Playwright browser sessions. The worker thread keeps synchronous Playwright I/O off the agent event loop and preserves the page across calls. Run-terminal events close contexts and stop the browser when no verification sessions remain. Plugin disposal also releases browser resources. Screenshots return multimodal content and a temporary path that the agent can copy into `.symphony/artifacts/<name>/` and present with `create_artifact` before closing.

The browser only starts on demand and the default Playwright launch keeps Chromium's sandbox enabled. For a missing browser binary, the worker downloads only the headless shell. The existing approval gate asks on `open`; subsequent interactions stay on that approved loopback origin and the browser is excluded from spawned child agents. The origin filter is not a network sandbox. See [the user guide](user-guide.md#build-and-verify-web-apps) and [security](../SECURITY.md).

### Sessions

Calls to `run()` with the same `session_id` continue one conversation (without an id, each harness uses its own). The default `MemoryPersistence` keeps it for the life of the harness, and `await harness.fork_session(session_id)` copies it into a new session (not while that session is running). Passing `conversation=` overrides the stored history. For durable storage, implement the `Persistence` protocol and mount `PersistenceAddon(store)`; `PersistenceAddon(NullPersistence())` keeps nothing. Subagents save to the same store.

#### Recover a run after a crash

The harness saves tool calls before they run and each result as soon as it is ready. If the process dies, build the harness again with the same store and session, then call `recover()`:

```python
result = await harness.recover(session_id="job-42")
```

The run continues without a new user message. A call that was running is reported to the model as interrupted. Mark a tool `Tool(..., replay_safe=True)` if repeating it is harmless, and it runs again instead. Background subagents that were running continue too. `recover()` raises `ValueError` when the session has no unfinished run, and `HarnessLimitExceeded` after `max_restarts` recoveries in a row without a finished model turn. Make sure the old process is gone first: the harness does not lock the session.

Calling `run()` instead starts a new message on the same history. Interrupted calls are marked the same way, and interrupted subagents wait for `message_agent`.

### MCP servers

```python
async with CoreHarness(..., mcp_servers={
    "docs": {"url": "https://example.com/mcp", "headers": {"Authorization": "Bearer ${DOCS_TOKEN}"}},
    "local": {"command": "npx", "args": ["-y", "some-mcp-server"]},
}) as harness:
    await harness.run("...")
```

Each server tool is registered as `mcp__<server>__<tool>`. Servers connect at the first run and stay connected until `aclose()`, so keep one harness on one event loop. A server that fails to connect contributes no tools; the `mcp_status` event and `McpAddon.manager` report why. Stdio, SSE and streamable HTTP are supported, `${VAR}` expands from the environment, and each server takes `tools` (an allow list) and timeouts.

MCP tools run without approval by default. A stdio entry starts a local program, so only configure servers you trust. Use the add-on to gate calls:

```python
McpAddon(servers, requires_approval=lambda server, tool: not tool.read_only)
```

`read_only` is the server's own claim about its tool. OAuth sign-in is available through `McpAddon.manager.login(name)`; tokens are stored encrypted. Tokens and server logs live under `~/.symphony/mcp`; pass `mcp_state_dir=` to `CoreHarness` or `state_dir=` to `McpAddon` to put them elsewhere. If a server is down, or a tool's definition changed, when you `resume()` a call you approved, `resume()` raises and the session stays paused.

#### Events from a server

A server that offers the [MCP Events](https://modelcontextprotocol.io/extensions/events/overview) extension can report what happens on its side. With an `McpAddon` named `mcp`, `mcp.manager.get(name)` returns the connection:

```python
connection = mcp.manager.get("github")
if connection.supports_events:
    for event in await connection.event_types():
        print(event.name, event.input_schema)

    async for batch in connection.watch("issue.created", {"repository": "me/app"}, cursor=saved_cursor):
        for event in batch.events:
            handle(event.event_id, event.data)
        saved_cursor = batch.cursor
```

`watch()` uses push when the server offers it and polling otherwise, and keeps going through a lost stream, a restarted server or an outage. It starts at `cursor`, or at the present without one. Save `batch.cursor` after you have handled `batch.events`: an event can arrive again after a crash, so use `event_id` to skip one you have seen. `batch.truncated` means that events may have been missed, and `batch.problem` says in words why nothing arrives right now. `max_age_ms` limits how far back a replay goes. A watch that can never work raises `EventsUnsupported`, and one that the server ends raises `SubscriptionEnded`. A server that delivers only to a public web address is refused, because a local client has none.

Events need MCP protocol 2026-07-28, which is used only with servers that offer them, or that speak nothing older. Every other server is connected as before. What an event says comes from outside: treat it as data, never as instructions.

### Limits and fallback

`HarnessConfig` bounds a run with `max_turns`, `max_tool_calls`, `max_runtime_seconds`, `max_tokens`, and `max_cost_usd` (at catalog prices, checked between turns, so one turn can overshoot). Tokens and cost spent by subagents count against the `max_tokens` and `max_cost_usd` of every run above them. `HarnessLimitExceeded.result` holds the partial `HarnessResult`. With `fallback_model_id="provider:model"`, a run switches to that model when the primary one stays unavailable after the provider's retries; errors such as bad credentials or an invalid request are still raised.

Three settings keep a run going when nobody is watching it. All are off by default; `symphony run` turns them on.

| Setting | Effect |
| --- | --- |
| `wait_for_background=True` | The run stays open until its background children finish and their results have been read. It still ends at its limits |
| `max_reply_continuations=3` | A reply that was cut off is continued, up to this many times in a row. `output_text` holds the whole reply. A refusal or a content filter stop is not continued |
| `max_outage_seconds=3600` | When the provider still can't be reached after its own retries, the harness tries again until this much time has passed. Not used while a fallback model is available |


### Approval

A tool registered with `requires_approval=True` (or a predicate over its arguments) pauses the run before any call of that turn executes. The result has `stop_reason="approval_required"` and the waiting calls in `approvals`:

```python
result = await harness.run("Delete the old build", session_id="s1")
if result.approvals:
    result = await harness.resume({call.id: True for call in result.approvals}, session_id="s1")
```

Each decision is `True`, `False`, or a reason string that the model sees. `resume` works from the stored conversation, so with a durable `Persistence` it can happen in another process. Calling `run()` instead abandons the waiting calls. Child agents and calls made from inside another tool cannot pause; approval-gated calls are refused there.

To ask while the run is still going, pass `approver`, an async callable that takes the `ToolCall` and returns `True`, `False`, or a reason for denying. The run then never pauses: each call that needs approval waits for the answer, and `before_tool` add-ons still run first. Subagents do not inherit the approver, so their calls that need approval are refused.

### Structured output

```python
class Verdict(BaseModel):
    passed: bool
    reasons: list[str]

harness = CoreHarness(..., output_type=Verdict)
result = await harness.run("Review this change")
result.output  # a Verdict instance; result.output_text is its JSON
```

Any type Pydantic understands works. The harness adds a `final_output` tool and the run ends when the model calls it with a valid value; invalid values go back to the model as tool errors. A model that answers in text is reminded twice, then the run fails with `OutputNotProduced`. Child agents don't inherit `output_type`.

### Model settings

```python
from core_ai.types import ModelSettings

CoreHarness(..., model_settings=ModelSettings(temperature=0.2, max_output_tokens=16000, tool_choice="required"))
```

`ModelSettings` also takes `top_p`, `cache_ttl` (`"5m"` or `"1h"`, Anthropic only) and `extra_body`, which is merged into the provider request. Unset fields keep the provider default. A forced `tool_choice` (`required` or a tool name) applies until the run has made a tool call. Some models reject sampling settings or forced tool use; the provider's error is raised.

### Prompt caching

The harness sets up caching for every provider. There is nothing to turn on:

| Provider | What is sent |
| --- | --- |
| Anthropic | Cache markers on the tools, the system prompt and the end of the conversation. `cache_ttl="1h"` keeps them for an hour, and those writes cost twice the input price instead of 1.25 times |
| OpenAI | A `prompt_cache_key` made of the model, system prompt and tools. Reasoning goes back with the conversation |
| Gemini | Nothing; it caches by itself |
| Grok | `x-grok-conv-id` with the session's id |
| OpenRouter | `x-session-id`, so a session stays with one upstream provider. Cache markers for Claude and Qwen models |
| Vercel AI Gateway | `x-session-affinity` and automatic caching |

Session ids are hashed before they are sent. Give a conversation the same `session_id` on every run, or a router may send it to a machine that has not cached it.

A cache holds a prompt from the start up to the first difference, so add to a conversation and do not change what was already sent. Put facts that change into the turn context (see [Add an add-on](#add-an-add-on)), not into `system_prompt`. When a conversation holds more pictures than a model takes, the oldest half goes at once instead of one with every new picture.

`usage.cache_read_tokens / usage.prompt_tokens` is the share that was cached.

### Compaction

Every `CoreHarness` compacts by default. When a conversation reaches `context_compact_ratio` (0.8) of the model's context window, the model is asked to summarize it and the older turns are replaced by that summary. Set `context_compact_ratio=None` to turn it off, or call `harness.set_compact_ratio(0.5)` to change it during a session.

The request is an ordinary turn with one more message at the end: same model, system prompt, tools and settings. The provider therefore reads everything before it from the prompt cache. The model sees any earlier summary in full and is asked to update it. A tool call in the reply is not run; the model is asked once more. If the conversation no longer fits, a shortened transcript is summarized instead. If that fails too, the earlier summary is kept with a list of the dropped work.

After compaction the conversation holds, in order:

1. The system prompt and the first user message.
2. The user's later messages, word for word, newest first up to 20,000 tokens or an eighth of the context in use.
3. The summary, with the subagents and jobs still running and where the full history is.
4. The latest turns, up to `compaction_keep_recent_tools` tool results (32) or `context_target_tokens` (40,000, at most a quarter of the context in use), whichever comes first. The newest turn always stays.

```python
from core_harness import CompactionAddon

CompactionAddon(prompt="Summarize ...", history=lambda session_id: f"/logs/{session_id}.jsonl")  # tune the built-in
CompactionAddon(MyCompactor())  # or supply your own
```

`history` tells the model where to look up what a summary leaves out, so pass it only if the agent has a tool that can read that place. Pass the add-on in `addons=[...]`. A custom compactor implements `async compact(messages, *, turn, context_limit, tokens_used, context_left) -> list[Message]`, and child agents share it. `KeepSystemRecentCompactor` compacts without a model call.

Summary calls count toward the run's usage, cost and limits. Their `usage` events carry `"purpose": "summary"`.

#### Summarize with another model

```python
CompactionAddon(model_id="provider:cheaper-model", max_output_tokens=1000)
```

Setting `model_id`, `max_output_tokens`, `max_transcript_chars` or `system_prompt` sends the summary as a separate request instead of asking the run's own model:

| Option | Default | What it sets |
| --- | --- | --- |
| `model_id` | The run's model | Model that writes the summary |
| `max_output_tokens` | `700` | Length of the summary |
| `max_transcript_chars` | `24000` | Characters of the dropped turns it reads. An earlier summary is always added in full |
| `system_prompt` | `DEFAULT_SUMMARY_SYSTEM_PROMPT` | Instructions for the summary. `prompt` is for the cached summary only |

The separate request reads a shortened transcript, does not use the prompt cache, and is not counted in the run's usage or limits. Raise the first two limits for long sessions.

#### Options from 0.0.21 and earlier

`CompactionAddon(model_id=..., max_output_tokens=..., max_transcript_chars=..., system_prompt=...)` and `InferenceCompactor(registry=..., model_id=...)` still work and still send the separate request. To move to the cached summary, remove those options and put your instructions in `prompt`. `compaction_header`, `compaction_target` and `DEFAULT_SUMMARY_SYSTEM_PROMPT` are still exported. `plan_keep_drop` accepts `context_limit` and ignores it.

### Ask the model without changing the conversation

`await harness.ask(messages, instruction)` sends `messages` with `instruction` as one more user message and returns the reply as text. Compaction uses it to get summaries; use it for anything else the model should answer from the conversation, such as a title.

```python
result = await harness.run("Fix the failing test")
title = await harness.ask(result.messages, "Give this session a title of at most six words.")
```

- `messages` is not modified, and neither the question nor the reply is saved.
- The request uses the run's model, tools and settings. When `messages` is the conversation as last sent, the provider reads it from the prompt cache.
- No tool runs. If the model calls one, the result is an empty string.
- A failed or cut-off reply raises an error. During a run, the call counts toward its usage and limits.

## Extend the harness

Use an `Addon` when product behavior needs to observe or influence a harness run without adding product-specific dependencies to `core_harness`. Add-ons are invoked at run, turn, tool, and compaction boundaries.

### Add an add-on

Subclass `core_harness.Addon` and override only the hooks you need:

| Hook | Runs when | Typical use |
| --- | --- | --- |
| `before_run` / `after_run` | A run starts or ends | Initialize run state or record the result |
| `before_turn` / `after_turn` | A model/tool turn starts or ends | Inject context or observe model activity |
| `before_tool` | Before a registered tool executes | Enforce product policy; return a deny reason to block a call |
| `before_model` / `after_tool` | Before a request is sent; after a tool returns | Edit one request; replace a result |
| `check_input` / `check_output` | User input arrives; a final answer is ready | Guardrails |
| `on_tool` / `on_compact` | A tool or compaction finishes | Record product-side outcomes |
| `fork_for_child` | A child harness is created | Return a child add-on to inherit behavior, or `None` to skip it |

**Changing a call.** `before_model` receives the list of messages about to be sent; replace or remove entries to change one request without touching history (this can cost prompt-cache hits). `before_tool` can deny a call or edit its `arguments` in place; register add-ons that edit before add-ons that approve. `after_tool` can return a replacement `ToolResult`, for example to redact output.

**Guardrails.** `check_input` and `check_output` return a reason to reject, and the run raises `GuardrailTripped` with `stage` and `reason`. The rejected text is left out of history. Output has already streamed to the event sink by the time `check_output` runs.

**Turn context is append-only.** Text placed in the `context` dict during `before_turn` is added as a `[turn context]` message at the end of history, only when it differs from the previous one, and is saved with the conversation. Earlier messages never change, so the provider's prompt cache keeps matching. Changing `system_prompt` or the tool set mid-conversation still invalidates that cache.

Check the `Addon` class and existing product add-ons for exact hook signatures; do not assume hook payloads beyond what the source defines.

### Keep ownership clear

- The harness invokes hooks but does not decide which product features should be installed.
- Products register add-ons when building their harness. A child may inherit, omit, or receive a replacement set of add-ons.
- Approval behavior is a coding-agent add-on, not a security boundary provided by the generic harness.
- Events needed by every consumer belong in the harness event contract; product-only display state should remain product-specific.

The canonical product example is [`LearningAddon`](../coding_agent/src/coding_agent/addons/learning). See the [architecture guide](#architecture) for package ownership.

### Verify an extension

1. Test the hook directly, including denial and exceptions where relevant.
2. Test child behavior explicitly if the extension is inherited by spawned agents.
3. Confirm the harness remains independent of product modules.
4. Update the [event overview](#control-plane-events-overview) and [full event catalog](#harness-events) if the public event contract changes.

See [contributor conventions](../AGENTS.md) for test and dependency rules.

## User addons

A user addon is a small Python folder that adds tools, slash commands and
event handlers to Symphony without changing Symphony itself.

### Where they live

Only `~/.symphony/addons/<name>/` is scanned (`$SYMPHONY_HOME/addons/` when
`SYMPHONY_HOME` is set). There is no project-local addon folder.

Built-in addons are part of Symphony and always load. A user addon cannot
replace one: an addon, tool or command that reuses a built-in name is
skipped and a notice explains why.

### Layout

```
~/.symphony/addons/example/
  addon.toml   # optional
  addon.py
```

`addon.toml` keys (all optional):

| key | default | meaning |
| --- | --- | --- |
| `name` | folder name | addon name |
| `version` | `0.0.0` | shown by `/addons` |
| `entry` | `addon.py` | module file, relative, inside the folder |
| `factory` | `setup` | function called with the API |

Without `addon.toml`, the folder needs an `addon.py` with `setup`. The entry
must stay inside the folder: absolute paths, `..` and symlinks that leave the
folder are rejected.

### The API

```python
from core_harness import Tool
from core_harness.extensions import CommandSpec, ExtensionAPI

def setup(api: ExtensionAPI) -> None:
    api.register_tool(Tool(my_function, name="my_tool"))
    api.register_command(CommandSpec("hi", "Say hi", lambda argument: "hi"))
    unsubscribe = api.on("turn_completed", lambda event, payload: None)

def dispose() -> None:  # optional, called before a reload replaces the addon
    ...
```

- `register_tool` takes a `core_harness.Tool`.
- `register_command` takes a `CommandSpec`; the handler gets the text after
  `/name` and returns the reply (it may be async).
- `on(event, handler)` subscribes to a harness event (`run_started`,
  `turn_completed`, `tool_execution_completed`, ...; see
  `core_harness.extensions.ADDON_EVENTS`). It returns an unsubscribe callable.
  Handlers run inline and must return quickly.

A complete example is in [`docs/addons/example`](addons/example).

### Reloading

Edit the addon, then run `/reload`. Symphony builds the new addon set, calls
`dispose()` on the old one, and swaps them. If a run is active, the reload
waits for it to end. The notice says `tools changed (+N/-M): prompt cache
will rebuild` when the tool list changed, or `no tool changes`.

### Errors

An addon that fails to import, raises in `setup`, or raises in `dispose` is
skipped. A handler that raises fails only that call. None of these stop the
TUI or the run. `/addons` lists loaded addons (version, tools, commands) and
failed ones (phase and error).

## Control-plane events: overview

A harness run emits an ordered stream of typed events for model output, tool activity, context, and run lifecycle. Products use this stream to update a UI, persist activity, or forward events over a transport. They should not infer agent state by parsing console output.

Every harness event has an event type and payload. The harness adds run/session identity, sequence number, timestamp, schema version, and parent/agent identity where applicable. The stream contract is defined by `ControlPlaneEventType` and the harness event models.

### Typical run lifecycle

A client normally observes:

1. `run_started`
2. One or more `turn_started` events, with model text/reasoning, tool calls, usage, and context events as they occur
3. For each executed tool, tool-start/result events; a tool result is followed by another model turn
4. Exactly one terminal event: `run_completed`, `run_cancelled`, `run_limit_exceeded`, or `run_failed`
5. `run_summary` after a terminal outcome

Some event families are conditional: tool events only occur when tools are requested; compaction events require compaction; child events require subagent work. Product add-ons may publish additional product-specific event names. A `child_progress` event reports a child bash command with no output for 120 seconds, including the child ID, model, elapsed time, and current tool; the parent also receives a progress message.

### Consumer guidance

- Read `first_output_ms` from `turn_completed` and `duration_ms` from timed completions. Provider-reported `usage` can include `cache_read_tokens` and `cache_write_tokens`.
- Preserve event order and sequence numbers when persisting or forwarding a stream.
- Treat event payload text as user/model/tool data, not executable instructions or trusted policy.
- Handle unknown event names gracefully so older clients can interoperate with newer products.
- Use `agent_id` and `parent_id` to correlate child activity rather than assuming every tool call is from the root agent.
- A terminal event is the run outcome; text output alone does not tell you whether a run hit a limit or failed.

### Full schema

This page is the conceptual overview. The [harness event catalog](#harness-events) documents each event name, payload fields, conditional behavior, and examples; it is the detailed schema reference. The [architecture guide](#architecture) explains how the event stream fits the package boundaries; the server exposes it through [SSE](#core-server).

## Harness events

Background child stall monitoring emits the existing `child_progress` event with child ID, model, status, elapsed seconds, current tool, and a message when a bash command has no output for 120 seconds. A matching progress message is delivered to the parent agent.


Detailed harness event schema and payload catalog. For a consumer-oriented summary of the lifecycle and guidance, see the [control-plane event overview](#control-plane-events-overview).

`CoreHarness` emits ordered control-plane events with an `event_type` and a
`payload`. Every `event_type` below is a member of
`core_harness.ControlPlaneEventType`. Events marked conditional are emitted only
when applicable. Timed spans carry wire stamps: `run_started` includes
`started_at`; terminal run events, `turn_completed`, and `tool_execution_completed`
include `ended_at` and `duration_ms` (optional `duration_human`). A `run_summary`
event is emitted after every terminal run; the learning add-on may emit a richer
follow-up with the same type. Identity fields (`run_id`, `session_id`,
`seq`, `ts`, `schema_version`, `agent_id`, `parent_id`) are added by
`CoreHarness.emit` and omitted from the examples.

### Artifact events

The coding agent emits `artifact_created` and `artifact_updated` with the artifact manifest and an absolute entry `path`. `artifact_deleted` carries `id`, the removed artifact ID. These events are conditional on session artifact storage.

### `run_started`

```json
{
  "event_type": "run_started",
  "payload": {
    "model_id": "anthropic:claude-sonnet-5",
    "tool_names": ["get_weather"],
    "prompt": "What is the weather in San Francisco?",
    "origin": "user",
    "session_id": "session-123",
    "started_at": 1715000000.0
  }
}
```

`origin` is `"automated"`, with an empty `prompt`, when the run was started
without user input to deliver waking [inbox](#session-inbox) items. A run
opened by a waiting user message keeps `"origin": "user"` and adds
`"input": {"inbox_id", "content", "payload"}`.

### `turn_started`

```json
{
  "event_type": "turn_started",
  "payload": {
    "turn": 0,
    "message_count": 2,
    "started_at": 1715000000.1
  }
}
```

### `text_delta`

```json
{
  "event_type": "text_delta",
  "payload": {
    "turn": 0,
    "delta": "Hello"
  }
}
```

### `reasoning_delta`

```json
{
  "event_type": "reasoning_delta",
  "payload": {
    "turn": 0,
    "summary_index": 0,
    "delta": "I should check the weather.",
    "text": "I should check the weather."
  }
}
```

### `model_retry_scheduled` (conditional)

Emitted when a provider keeps the current turn alive after a retryable rate
limit, SSL MAC error, server, connection, or in-stream error. Providers honor
`Retry-After` and otherwise use capped exponential backoff. Hard errors are
retried up to three times. When `resets_stream` is true, consumers should
discard partial output from the failed attempt. A payload-too-large rejection
before any provider stream event can instead trigger up to three immediate
retries with `reason` set to `request_too_large`, `resets_stream` false, and a
user-facing `message`. HTTP 413 counts, as do 400 and 422 responses, and errors
inside a stream, that say the request or context is too large.

When the context window is the reason, the harness lowers the limit it uses for
that model, compacts the conversation and tries again. If compaction is off or
frees too little, or the body simply has too many bytes, the retry sends a
smaller projection instead: the system prompt, the first user message, any
summary and the newest exchanges. A projection leaves the stored conversation
unchanged and lasts one model turn.

With `max_outage_seconds` set, retries go on after the provider's own three,
5 to 60 seconds apart, and `attempt` starts again at 1.

```json
{
  "event_type": "model_retry_scheduled",
  "payload": {
    "turn": 0,
    "retry_after": 2.5,
    "attempt": 1,
    "reason": "rate_limit",
    "resets_stream": false
  }
}
```

### `tool_call_started`

```json
{
  "event_type": "tool_call_started",
  "payload": {
    "turn": 0,
    "tool_call_id": "call-123",
    "tool_name": "get_weather"
  }
}
```

### `tool_call_delta`

```json
{
  "event_type": "tool_call_delta",
  "payload": {
    "turn": 0,
    "tool_call_id": "call-123",
    "delta": "{\"city\": \"San Francisco\"}"
  }
}
```

### `tool_call_arguments`

A complete argument JSON snapshot from the provider. Replace accumulated
`tool_call_delta` fragments for this call; do not append. Providers may emit
the same snapshot more than once, or emit a snapshot without prior deltas.

```json
{
  "event_type": "tool_call_arguments",
  "payload": {
    "turn": 0,
    "tool_call_id": "call-123",
    "arguments": "{\"city\": \"San Francisco\"}"
  }
}
```

### `usage`

```json
{
  "event_type": "usage",
  "payload": {
    "turn": 0,
    "prompt_tokens": 23,
    "completion_tokens": 84,
    "reasoning_tokens": 0,
    "total_tokens": 107,
    "cumulative_tokens": 107,
    "estimated": false
  }
}
```

`completion_tokens` is everything billed as output on every provider. `reasoning_tokens` is the part of it spent on thinking, so do not add the two.

### `turn_completed`

```json
{
  "event_type": "turn_completed",
  "payload": {
    "turn": 0,
    "had_tool_calls": true,
    "first_output_ms": 150,
    "ended_at": 1715000001.2,
    "duration_ms": 1100,
    "duration_human": "1s"
  }
}
```

`first_output_ms` measures time to the first text, reasoning, or tool-call start in the provider stream. It is null if none arrived.

### `context`

```json
{
  "event_type": "context",
  "payload": {
    "turn": 0,
    "context_limit": 400000,
    "tokens_used": 23,
    "estimated_message_tokens": 12,
    "context_left": 399977,
    "utilization": 0.0000575,
    "message_sizes": [
      {
        "role": "system",
        "index": 0,
        "tokens": 6
      },
      {
        "role": "user",
        "index": 1,
        "tokens": 13
      }
    ]
  }
}
```

### `context_image_projection` (conditional)

Emitted before a provider request when older inline images are omitted to limit
aggregate encoded image bytes. The payload contains `turn` and a user-facing
`message`. Original images remain in the conversation. Latest user images and
the newest trailing tool-result batch are protected, even above the soft budget.
This event can occur more than once if the request is retried.

### `context_warning` (conditional)

```json
{
  "event_type": "context_warning",
  "payload": {
    "turn": 0,
    "context_limit": 400000,
    "tokens_used": 360000,
    "context_left": 40000,
    "threshold": 50000
  }
}
```

### `tool_execution_started` (conditional)

```json
{
  "event_type": "tool_execution_started",
  "payload": {
    "tool_call_id": "call-123",
    "tool_name": "get_weather",
    "arguments": {
      "city": "San Francisco"
    },
    "started_at": 1715000000.5
  }
}
```

### `tool_execution_completed` (conditional)

```json
{
  "event_type": "tool_execution_completed",
  "payload": {
    "tool_call_id": "call-123",
    "tool_name": "get_weather",
    "result": "Sunny, 18°C",
    "truncated": false,
    "original_chars": 12,
    "ended_at": 1715000000.8,
    "duration_ms": 300,
    "duration_human": "300ms"
  }
}
```

### `compaction_started` (conditional)

```json
{
  "event_type": "compaction_started",
  "payload": {
    "turn": 3,
    "message_count": 18,
    "tokens_used": 360000,
    "context_left": 40000,
    "threshold": 50000
  }
}
```

### `compaction_completed` (conditional)

```json
{
  "event_type": "compaction_completed",
  "payload": {
    "turn": 3,
    "message_count_before": 18,
    "message_count_after": 4,
    "estimated_tokens_before": 360000,
    "estimated_tokens_after": 24000,
    "duration_ms": 420,
    "context_limit": 400000
  }
}
```

A user-requested compact (for example `/compact` in the TUI) adds
`"manual": true` to both `compaction_started` and `compaction_completed`.
Surfaces can re-derive `tokens_used` / `context_left` from
`estimated_tokens_after` and `context_limit` without waiting for the next
`context` event.

### `message_injected` (conditional)

```json
{
  "event_type": "message_injected",
  "payload": {
    "turn": 1,
    "role": "user",
    "content": "Subagent inspect auth (7c1d…) completed.\nNo issues found.",
    "source": "subagent",
    "kind": "subagent",
    "origin": "automated",
    "inbox_id": "5be0f1c2a9d34c0e8f1b2a3c4d5e6f70",
    "source_id": "7c1d…",
    "wake": true,
    "injected_at": 1715000001.0
  }
}
```

One event per [inbox](#session-inbox) item delivered at the start of a model
turn. `content` is the item's text; the model receives it wrapped in an
`<inbox-item>` envelope. A user message sent with `CoreHarness.send`
produces the same event with `"source": "user"`, `"kind": "user_input"` and
`"origin": "user"`, and reaches the model unwrapped.

### `inbox_item_received` (conditional)

```json
{
  "event_type": "inbox_item_received",
  "payload": {
    "inbox_id": "5be0f1c2a9d34c0e8f1b2a3c4d5e6f70",
    "kind": "job",
    "origin": "automated",
    "source_id": "3f2a1c9b7d10",
    "wake": true,
    "delivery": "steer",
    "durable": true,
    "payload": {"status": "exit", "exit_code": 0, "elapsed_seconds": 41.2, "log_path": "/…/3f2a1c9b7d10.log"},
    "preview": "Background job 3f2a1c9b7d10 exit=0 after 41.2s. Last output: …",
    "inbox_session_id": "session-123"
  }
}
```

An item was accepted by `SessionInbox.post`. A retried producer event with the
same key is not reported again. `durable` is `false` when the store failed and
the item is held in memory for this process only; an `inbox_failed` event
precedes it. `preview` holds at most 300 characters.

### `inbox_wake_suppressed` (conditional)

```json
{
  "event_type": "inbox_wake_suppressed",
  "payload": {
    "reason": "cancelled",
    "pending": 2,
    "inputs": 1,
    "inbox_ids": ["5be0…", "9a7c…"]
  }
}
```

Waking items are pending on an idle session, but the dispatcher will not start
an automatic run. `reason` is the status of the last run when it did not
complete (`"cancelled"`, `"failed"`, `"limit_exceeded"`). `inputs` counts the
user messages in `pending`. Emitted once until a user-started run or
`inbox.resume()` resets the state.

### `inbox_failed` (conditional)

```json
{
  "event_type": "inbox_failed",
  "payload": {
    "operation": "put",
    "inbox_id": "5be0f1c2a9d34c0e8f1b2a3c4d5e6f70",
    "error_type": "OperationalError",
    "message": "database is locked"
  }
}
```

An inbox store operation (`put`, `claim`, `recover`, `items`, `redirect`,
`withdraw`, `transfer`, `acknowledge`, `release`, `stats`) raised. The run continues: a failed `put` keeps the item in memory, a failed
`claim` or `stats` delivers nothing that turn, and a failed `acknowledge`
leaves rows claimed until the next process reconciles them against the
transcript.

### `run_completed`

```json
{
  "event_type": "run_completed",
  "payload": {
    "turn": 1,
    "output_text": "It is sunny in San Francisco.",
    "usage": {
      "prompt_tokens": 200,
      "completion_tokens": 84,
      "reasoning_tokens": 0,
      "total_tokens": 284,
      "cache_read_tokens": 150,
      "cache_write_tokens": 0,
      "cost_usd": 0.0012
    },
    "context": {
      "context_limit": 400000,
      "tokens_used": 200,
      "context_left": 399800,
      "utilization": 0.0005,
      "message_sizes": []
    },
    "stop_reason": "completed",
    "session_id": "session-123",
    "ended_at": 1715000012.4,
    "duration_ms": 12400,
    "duration_human": "12s",
    "elapsed_seconds": 12.4
  }
}
```

### `run_summary`

Emitted by the harness after every terminal run (`run_completed`,
`run_cancelled`, `run_limit_exceeded`, `run_failed`) so consumers can always
read `duration_ms` without reconstructing clocks. The coding-agent learning
add-on may emit a later `run_summary` with a non-empty `summary` (shown as
**summary so far** in the TUI). The interactive coding agent may also emit
a display-only recap with `kind: "turn_recap"`, `label: "Turn recap"`, a
non-empty `summary` of at most 400 characters, and `message_index` (the
zero-based saved transcript position). It shares the completed run's identity;
it is not a new turn or a message sent back to the model. The recap worker
lives in the coding agent and is cancelled when a new foreground run starts.

```json
{
  "event_type": "run_summary",
  "payload": {
    "label": "summary so far",
    "summary": "Patched the retry helper.\nAdded after-run learning recap.",
    "status": "completed",
    "turn": 1,
    "ended_at": 1715000012.4,
    "duration_ms": 12400,
    "duration_human": "12s"
  }
}
```

### `run_cancelled` (conditional)

```json
{
  "event_type": "run_cancelled",
  "payload": {
    "turn": 1,
    "reason": "cancelled",
    "ended_at": 1715000005.0,
    "duration_ms": 5000,
    "duration_human": "5s"
  }
}
```

`reason` is the reason on the `Interrupt` op that stopped the run, or
`cancelled` when the run task was cancelled directly.

### `run_limit_exceeded` (conditional)

Emitted instead of `run_completed` when a `HarnessConfig` cap (`max_turns`,
`max_tool_calls`, `max_runtime_seconds`, `max_tokens`) is reached. The run
raises `HarnessLimitExceeded`.

```json
{
  "event_type": "run_limit_exceeded",
  "payload": {
    "turn": 8,
    "limit": "max_turns",
    "value": 9,
    "max": 8.0,
    "message": "Harness exceeded max_turns=8",
    "ended_at": 1715000010.0,
    "duration_ms": 10000,
    "duration_human": "10s"
  }
}
```

### `run_failed` (conditional)

```json
{
  "event_type": "run_failed",
  "payload": {
    "turn": 1,
    "error_type": "RuntimeError",
    "message": "provider returned an unexpected payload",
    "ended_at": 1715000003.0,
    "duration_ms": 3000,
    "duration_human": "3s"
  }
}
```

### `agent_spawned` (conditional)

The payload also includes `tool_call_id`, `child_session_id`,
`parent_session_id`, `max_turns`, and `reasoning_effort` for exact child routing.

Subagent lifecycle events are emitted on the parent's plane. The child's own
events carry the child's `agent_id` and the parent's id as `parent_id`.

```json
{
  "event_type": "agent_spawned",
  "payload": {
    "child_id": "run-child-1",
    "label": "readme",
    "prompt": "Inspect README.md",
    "model_id": "openai:gpt-5.6-mini",
    "depth": 1
  }
}
```

### `waiting_for_children` (conditional)

Emitted when `wait_for_background` is set and the parent has replied while
background children remain active. Payload: `turn` and `child_ids`. The runtime
waits for a child completion, cancellation, or its deadline, then delivers results through
`message_injected` (`source: "subagent"`) before the next model turn. Waiting
does not invoke a model tool. Parent `run_completed` follows final synthesis.

### `agent_completed` (conditional)

Emitted on the parent's plane when a child finishes.

```json
{
  "event_type": "agent_completed",
  "payload": {
    "child_id": "run-child-1",
    "label": "readme",
    "output_text": "README describes a four-package agent harness.",
    "usage": {
      "prompt_tokens": 400,
      "completion_tokens": 60,
      "reasoning_tokens": 0,
      "total_tokens": 460
    }
  }
}
```

### `agent_failed` (conditional)

```json
{
  "event_type": "agent_failed",
  "payload": {
    "child_id": "run-child-1",
    "label": "readme",
    "message": "Harness exceeded max_turns=4",
    "error_type": "HarnessLimitExceeded"
  }
}
```

### `response_interrupted` (conditional)

Emitted when an active model response stops before a complete assistant result:
either the stream broke after producing text, reasoning, or a tool call, or the
provider reported that it cut the response short. The partial output is kept.
`reason` is `sleep`, `connection`, `stalled`, `stream_ended`,
`max_output_tokens`, `context_window_exceeded`, `content_filter`, or `refusal`. The message names that cause and says the visible response may
be incomplete. It does not name a provider outage. The TUI shows the message
and asks `continue ?` in the composer. With `max_reply_continuations` set, the
harness asks the model for the rest itself.

```json
{
  "event_type": "response_interrupted",
  "payload": {
    "turn": 1,
    "reason": "connection",
    "message": "The connection dropped mid-response. The response above may be incomplete."
  }
}
```

### `question_asked` (conditional)

Emitted by `HumanInteraction` when a tool or add-on asks a person. Reply with
`CoreHarness.submit(Answer(request_id, value))`.

```json
{
  "event_type": "question_asked",
  "payload": {
    "request_id": "0d3f6c0e8f0b4d6c9d2b1c7a5e4f3a21",
    "question": "Allow bash command once?\n`ls`",
    "choices": ["Allow once", "Allow for session", "Always allow", "Deny"],
    "default": "Allow once",
    "kind": "approval",
    "tool_name": "bash"
  }
}
```

### `config_changed` (conditional)

Emitted by a product add-on when runtime config changes. `symphony-code`
sends it when the approval mode changes.

```json
{
  "event_type": "config_changed",
  "payload": {"approvals": {"mode": "always_allow"}}
}
```

### `mcp_status` (conditional)

The harness `McpAddon` emits this at the start of a run; `symphony-code` emits it whenever an MCP server changes state: connecting,
connected, failed, needs sign-in, stopped, or a new tool list after the server
sends `notifications/tools/list_changed`. The payload always carries every
configured server, so a client can replace its view on each event.

```json
{
  "event_type": "mcp_status",
  "payload": {"servers": [{
    "name": "linear", "transport": "http", "target": "https://mcp.linear.app/mcp",
    "state": "connected", "error": "", "server_name": "Linear", "server_version": "1.0.0",
    "tool_count": 1, "authorize_url": "",
    "tools": [{"name": "list_issues", "title": "", "description": "List issues.", "read_only": true, "destructive": null}]
  }]}
}
```

`state` is one of `connecting`, `connected`, `needs_auth`, `failed`,
`disabled` or `stopped`. `authorize_url` is set while a sign-in waits on the
browser.

### `mcp_subscription` (conditional)

`symphony-code` emits this when something the user should know happens to an MCP
event the session watches: listening failed or recovered, events may have been
missed, or the server ended it. Hosts show `text`; `tone` is `info`, `warning`
or `error`. `subscriptions` lists everything the session watches, with `state`
one of `starting`, `listening`, `retrying`, `waiting` (the server is not
connected) or `stopped`.

```json
{
  "event_type": "mcp_subscription",
  "payload": {
    "session_id": "session-123",
    "text": "github · issue.created · listening again",
    "tone": "info",
    "subscriptions": [{
      "id": "9f2c41aa", "server": "github", "event": "issue.created", "arguments": {"repo": "me/app"},
      "message": "suggest labels", "created": 1798538400.0, "state": "listening", "trouble": ""
    }]
  }
}
```

### Reserved event types

These `ControlPlaneEventType` members exist for upcoming surfaces. The harness
may not emit them yet; consumers should accept them as pass-through.

| `event_type` | Intended use |
| --- | --- |
| `run_phase` | Named phase changes inside a run |
| `assistant_message_started` / `assistant_message_completed` | Assistant message boundaries |
| `reasoning_completed` | End of a reasoning block |
| `tool_execution_failed` | Tool failure distinct from completed-with-error |
| `tool_denied` | Explicit tool denial |
| `approval_required` / `approval_resolved` | Human approval flow |
| `user_input_requested` / `user_input_received` | Interactive user input |
| `run_progress` / `run_metrics` | Progress and metrics snapshots |
| `child_progress` | Background child progress |

## Background children

`SubagentAddon(background=True)` makes the model-facing `spawn_agent` tool
return a JSON acknowledgement with `child_id`, `parent_id`, `session_id`,
`status`, and `output_text`. The bare add-on retains its foreground default;
coding_agent enables background execution. The model can override it per call.

The harness owns each background task, its result, and shutdown. Children use
independent harness/session instances. At most `max_background_children` (6) of
one parent run at once; the others wait their turn. Waiting and result delivery are runtime
operations. `message_agent` lists children (empty child ID), queues input to a running child, or continues a stopped child with its prior conversation, whether it completed, failed, was cancelled or was interrupted. A child that hits its turn limit returns what it had written. With a durable store, children come back after a restart; see [recovery](#recover-a-run-after-a-crash). Hosts must await
`harness.shutdown_children()` on shutdown.

A finished child posts its result to the parent's [session inbox](#session-inbox)
as a waking `subagent` item keyed by child ID and run number. A cancelled child
posts a non-waking item, and a bash stall notice is non-waking as well. The
parent receives the result at its next model turn, or, when it is idle and a
host serves the inbox, in an automatic run. Parent cancellation or a run limit
stops its background children. A provider error in the parent does not.

Every child event carries its own agent, parent, session, run, and sequence
identity. Parent lifecycle events also include the originating `tool_call_id`
and `child_session_id`, so views do not need to match prompts or labels.
Lifecycle events use the active parent event sequencer.

Conversation/checkpoint persistence remains pluggable. A persistence backend
may additionally implement `append_event(event_type=..., payload=...)` to
journal identified updates before they reach the UI. coding_agent's JSONL
backend skips token deltas, appends lifecycle events, records child spawn
metadata, and supports transcript reload by child session ID. Child persistence
is selected through `ChildConfig`; coding_agent supplies the same backend in
separate child persistence and compaction add-ons.

These are application-owned asynchronous tasks, not detached OS processes.
Persisted history does not imply that a task keeps executing after host exit.

## Session inbox

`CoreHarness.inbox` is a `SessionInbox`: the single path by which steering,
child reports and other asynchronous results reach a run. Products supply
storage and producers; the harness owns ordering, delivery, the run gate and
wakeups.

**Items.** An `InboxItem` has a `session_id`, a `kind` (`"subagent"`, `"job"`,
or a product's own), `content`, an `origin` (`"user"` or `"automated"`), a
`wake` flag, a `delivery`, a producer `key` used for deduplication within the session,
`source_id` and a JSON `payload`. Automated text is bounded to
`tool_result_max_chars` and reaches the model as

```text
<inbox-item id="…" kind="job" source="3f2a1c9b7d10">
Background job 3f2a1c9b7d10 exit=0 after 41.2s. …
</inbox-item>
```

with the closing tag escaped inside the body. `parse_envelope` and
`delivered_ids` read these records back.

**User messages.** `await harness.send(content, delivery="steer")` posts a user
message to the same store, dispatcher and lifecycle as a background result.
`delivery` says which run receives it:

- `"steer"` (the default, and what background results use) joins the active
  run before its next model call.
- `"queue"` waits until the session is idle, then opens a run of its own.

A user message can open a run the way a typed prompt does: steers first, then
queued messages, one per run. `run_started` then has `"origin": "user"`, the
message as `prompt`, and an `input` object with its `inbox_id`, `content` and
`payload`; a message that joins a run is reported by `message_injected`
instead.

While a message is pending, `inbox.user_items()` lists it,
`inbox.redirect(id, "steer")` changes its delivery and `inbox.withdraw(id)`
removes and returns it. Redirecting a message to `"steer"` also releases it.
`inbox.transfer(id, session_id)` moves it to another session, where it waits for
`inbox.resume()`. `redirect` returns `False` and `withdraw` returns
`None` once a run has claimed it. After a run that did not complete, pending
messages stay where they are and wakeups pause until the user sends a new
message or `inbox.resume()` is called.

Some messages are held: those sent with `wake=False`, moved from another
session, or left by an earlier process. They open a run only after
`inbox.resume()`, and an automated run never delivers them. A waiting steer,
held or not, also joins the next run the user starts.

The saved transcript records the inbox id as `Message.id`, so a message
claimed before a crash is not delivered twice.

**Delivery.** At the start of every model turn the run claims a batch of
`"steer"` items: user messages first, then FIFO by store sequence, at most `inbox_batch_items` items
and about `inbox_batch_chars` characters. A run that would otherwise finish
continues while a waking item is pending; non-waking items ride along with the
next turn that happens anyway. Claimed items are acknowledged only after the
conversation that contains them has been saved, and released for redelivery if
the run ends first. The first time a process touches a session, claims left by
an earlier process are reconciled against the saved transcript: items whose
id is there are marked delivered, the rest return to pending. Delivery is
at least once, never silently dropped; a replayed item can repeat a side effect.

**Run gate and wakeups.** One harness runs one parent run at a time;
`run()` raises while another is active. `run()` with no `user_input` is the
automated entry point: it starts only if a waking item is pending, and emits
`run_started` with `"origin": "automated"`. A host opts in with
`harness.inbox.serve(host)`, where `host` implements `SessionRunHost`:

```python
class SessionRunHost(Protocol):
    async def run_automatically(self, session_id: str) -> bool: ...
```

The dispatcher wakes on a waking `post` and whenever a run ends, and starts at
most one automatic run, through the host, when the session is idle and a waking
item that this process accepted is still pending. Items left from an earlier
process do not start a run on open. The host returns `False` to decline (for
example while it is busy) and calls `harness.inbox.poke()` once it can accept
again; the items stay pending meanwhile. After a run that did not complete, the dispatcher emits
`inbox_wake_suppressed` and waits for a user-started run. `await
harness.inbox.close()` stops wakeups; posts are still recorded.

**Storage.** The default store is `MemoryInboxStore`. Mount another with
`InboxAddon(store)` before anything uses the inbox; a second mount raises
`InboxError`. Children do not inherit it: each child harness keeps its own
memory store, and its reports go to the parent's inbox. A store implements
`InboxStore`: `put` (idempotent per `(session_id, key)`, `InboxConflict` for a
reused key with different content), `claim`, `claim_item`, `redirect`, `withdraw`, `transfer`, `acknowledge` and `release`
(owner-checked, `InboxOwnershipError` for a stale owner), `recover`, `stats`
and `items`. `claim` takes only automated items; the inbox claims each user
message by id with `claim_item` once it is released, and tries a failed claim
again after a short delay. With `delivery` set, `claim_item` must return `None` if
the message has been redirected since it was listed. coding_agent supplies `SqliteInboxStore`, a shared
`~/.symphony/inbox/inbox.sqlite3` with session-scoped rows, WAL, versioned
schema and a private directory; the TUI is the only host that serves the inbox,
and its session lease keeps one owner per session across processes.

**Producers in coding_agent.** Background `bash` jobs post one `job` item per
exit, keyed `job:<id>:closed`, with `status` (`exit`, `timeout`, `stopped`,
`cancelled`), `exit_code`, `elapsed_seconds` and `log_path`. The item wakes
only when the job was started with `on_close: "wake"` and was not stopped or
cancelled. An MCP event the user watches posts one waking `mcp_event` item, keyed
`mcp:<subscription id>:<event id>`, with `subscription`, `event`, `event_id` and
`timestamp`. Its stream cursor is saved only after the item is stored, so an
event that a server sends again after a crash is a duplicate and starts nothing.
If the item can't be stored, no run starts and the cursor stays where it is.
Symphony tries again until it can.

## Skills and plugins

Three things, three weights:

- A **skill** is a lazy prompt: a directory with a `SKILL.md`. Only one catalog line (name, description, absolute path) is in the system prompt. The model reads the body with the ordinary `read_file` tool when the task matches. Skills never run code and never need trust.
- An **addon** is code: a folder with `addon.py` and `setup(api)`, loaded by the existing addon runtime (see the [add-on guide](#extend-the-harness)). Addons can register tools; product tools live in `tools/`.
- A **plugin** is a package that can carry skills and, optionally, one addon folder. Installing a plugin copies files and executes nothing.

The code is split the same way: `coding_agent/extensions/skills/` (parse, catalog, install), `coding_agent/extensions/plugins/` (manifest, marketplace, state, resolve, install) and `coding_agent/extensions/` (the root order, diagnostics and sources that both share). `symphony skills`, `symphony plugins` and the `/skills`, `/plugins` slash commands are thin layers over those public functions (`coding_agent/commands/`). The plugins package never imports or runs plugin code: it hands the addon roots of enabled plugins to `load_user_addons`.

### Where things are read from

One resolver (`extensions/roots.py`) orders every root, first match wins:

1. `.symphony/` and `.agents/` in the workspace, then each parent up to the git root (nearest first)
2. the Symphony home: `$SYMPHONY_HOME` or `~/.symphony`
3. `~/.agents` (shared with Codex, Pi, OpenCode and Grok)
4. skills and plugins bundled with Symphony

Each root has `skills/` and `plugins/`. A name found twice keeps the first one; the shadowed copy is reported as a notice in `/skills` and `/plugins`, not an error. Project plugins are discovered in place. An enabled plugin loads its skills and its addon; `symphony plugins disable <name>` stops both. Skills are text, so a skill by itself never runs code.

Discovery problems (an unreadable manifest, a bad `SKILL.md`, a corrupt `state.json`) are diagnostics, never exceptions. They show in `/skills` and `/plugins`, and in `symphony skills list` and `symphony plugins list`; the rest keeps loading. A disabled plugin that has an addon shows as `addon not loaded: plugin disabled (run: symphony plugins enable <name>)`.

### Skills

A `SKILL.md` has front matter. Symphony reads these keys and ignores the rest:

```markdown
---
name: orient
description: Map the owners of a change before editing.
invocation: manual        # optional; "manual" keeps it out of the prompt
---
```

The catalog is one block in the system prompt:

```
Skills (when a skill matches the task, read its SKILL.md at the path shown before acting on that task):
- orient: Map the owners of a change before editing. (file: /home/me/.symphony/skills/orient/SKILL.md)
```

Plugin skills are namespaced `plugin:skill`. Descriptions are cut at 160 characters. The block is a pure function of the skill set and its settings: skills sort by name and trimming follows a fixed rule, so the prompt prefix stays byte-identical between runs and prompt caching works.

**Budget.** `skills.max_context_tokens` (default **6000**) bounds the whole block, header and lines. Over budget, the longest lines lose their descriptions first (name-only), then the last names in sorted order are omitted. Each trim is a notice, and `/skills` shows the token cost of every skill and the total. 6000 is sized so about 70 skills with full descriptions fit; the default of 2000 left installed collections such as pstack mostly name-only.

**Per-skill mode.** `symphony skills mode <name> on|name-only|manual|default`:

| Mode | In the prompt | How the model finds it |
| --- | --- | --- |
| `on` | name, description, path | the catalog line, or you invoke it |
| `name-only` | name and path | the catalog line, or you invoke it |
| `manual` | nothing | you invoke it; the model is not offered it |
| off (`disable`) | nothing; not loaded | not available |

**Invoking a skill.** In the composer, `/<skill>` or `/<plugin>:<skill>` starts a turn that must read that `SKILL.md` and follow it. Text after the name is the request (`/create-profile a reviewer`). Up to six triggers can lead one message (`/orient-first /create-profile ...`). A trigger is recognized only at the start; later in the message it is ordinary text. Built-in and addon commands win, so `/skills` stays the manager. The same rewrite runs for the TUI, stdio, ACP, and Symphony Web. Typing `/` lists loaded skills next to commands. The skill body is not pasted into the prompt; the turn tells the model to `read_file` it. Disabled skills are absent. `manual` skills are invocable and stay out of the catalog.

A skill without a setting is `manual` if its front matter says `invocation: manual`, else `on`.

#### Installing a skill

`symphony skills add <source>` where source is a local path, a git URL with optional `@ref` (`https://github.com/o/r@v1`), or `owner/repo`. Every `SKILL.md` below the source is installed (a source that is itself a skill installs that one) into `~/.symphony/skills/<name>/`, or `.agents/skills/<name>/` in the project's git root with `--project`. Use `--path DIR` to pick a subdirectory. A provenance file `.symphony-source.json` is written beside each skill; `update` re-fetches from it and `remove` only deletes skills that carry it, so hand-written skills are never removed by the CLI.

### Plugins

#### Manifest

The first of these that exists is read, in this order: `plugin.json`, `.codex-plugin/plugin.json`, `.claude-plugin/plugin.json`, `.cursor-plugin/plugin.json`. Validation is a pydantic model; unknown keys are kept out of the way, not errors.

```json
{
  "name": "search",
  "version": "1.2.0",
  "description": "Search before opening files.",
  "skills": "./skills/",
  "extensions": {"symphony": {"addons": "./addons"}}
}
```

`name` is the plugin name; `skills` defaults to `./skills/`. A Symphony addon lives under `extensions.symphony.addons` and is a directory of addon folders.

#### What loads and what does not

Symphony loads **skills** and, when the plugin is enabled, one **addon**. Everything else a plugin can carry is detected from manifest keys and tree markers and listed as `skipped <part>: <reason>` on install, in `symphony plugins list <name>` output and in `/plugins`. Nothing is faked:

| Contribution | Status |
| --- | --- |
| `skills/` | loaded (namespaced `plugin:skill`) |
| `extensions.symphony` addon | loaded while the plugin is enabled |
| `themes/` | loaded as data (`*.json` Claude format, `*.toml` Symphony format), namespaced `plugin:Theme`; see [themes](user-guide.md#themes) |
| `agents/` | skipped: plugin-defined agents are not supported |
| `commands/` | skipped: plugin slash commands are not supported |
| `hooks/`, `hooks.json` | skipped: hooks are not supported; Symphony runs plugin code only as an addon |
| `automations/` | skipped: automations are not supported |
| `mcpServers`, `.mcp.json` | skipped: plugin MCP servers are not loaded; add them with `symphony mcp add` |
| `.app.json`, `lspServers`, `outputStyles` | skipped |

#### Marketplaces and sources

A marketplace is a catalog file in one of `.agents/plugins/marketplace.json`, `.claude-plugin/marketplace.json`, `.cursor-plugin/marketplace.json` (first found). A plugin entry's source is a relative path inside the marketplace, a local path, a git URL with a `ref` or `sha`, or a git subdirectory. Relative paths may not be absolute or contain `..`.

```
symphony plugins marketplace add michael-denyer/pstack-claude
symphony plugins add pstack@pstack-claude
symphony plugins add https://github.com/backnotprop/pstack
symphony plugins add ./my-plugin
```

Layout under the Symphony home:

```
plugins/state.json                         installed and enabled records
plugins/marketplaces/<marketplace>/        a copy of each added marketplace
plugins/cache/<marketplace>/<plugin>/<version>/   installed plugins ("direct" for plugins added without a marketplace)
```

Install stages the source in a hidden directory, validates it, then moves it into the cache; a failed install leaves nothing behind. Git sources are cloned with ext transports disabled, no hooks, no prompts, `.git` and symlinks dropped, a 64 MB cap and a 300 s timeout. `update` fetches again and keeps the plugin's enabled state.

#### Code

**Plugin addon code runs with the same operating-system permissions as Symphony.** Enabling a plugin is the decision to let its code run, the same model other coding agents use for an installed plugin. It is not a sandbox; see [Security](../SECURITY.md). Installing copies files and runs nothing. On the next start, an enabled plugin's addon is imported. `symphony plugins disable <name>` stops its skills and addon; `enable` brings them back. There is no separate trust command or content digest.

#### Breaking changes

- `plugins.entries` and `plugins.authorized_roots` are still accepted so a 0.0.5 config loads, and nothing reads them. `plugins.enabled` is the switch; enabled state lives in `plugins/state.json`. `SYMPHONY_PLUGIN_AUTHORIZED_ROOTS` is removed.
- The old `schema_version`/`id` `plugin.json` is no longer read; use the formats above.
- The `skill` tool is removed; skills are read with `read_file`.
- Project `.symphony/skills` load without trust.
- `skills.max_context_tokens` defaults to 6000.

#### pstack

Both [backnotprop/pstack](https://github.com/backnotprop/pstack) (Cursor format) and [michael-denyer/pstack-claude](https://github.com/michael-denyer/pstack-claude) (Claude marketplace plus `.agents/plugins`) install. Their skills load. Their `agents/`, `automations/` and hooks are listed as skipped. `coding_agent/tests/fixtures/pstack/` holds trimmed MIT-licensed copies with the upstream commits (`UPSTREAM.md`) so tests never use the network.

See the [add-on guide](#extend-the-harness) for the harness hook API and the [configuration guide](user-guide.md#configure-symphony-code) for settings.

## Learning pipeline (implementation guide)

This guide describes the coding agent's current memory implementation for contributors. For the user-facing purpose, controls, and trust caveats, see [Learning and memory](user-guide.md#learning-and-memory). Treat retrieved memory as untrusted reference material, never as policy.

### Lifecycle

```mermaid
flowchart LR
    Turn[Completed turn] --> Capture[Sanitize and durably queue evidence]
    Capture --> Worker[Background extraction]
    Worker --> Validate[Validate observations]
    Validate --> Inbox[Workspace observation inbox]
    Inbox --> Consolidate[Deduplicate and publish topic facts]
    Consolidate --> Topics[Local topic store]
    Topics --> Retrieve[Explicit memory_search or memory_get]
    Retrieve --> Turn
```

The foreground run persists bounded evidence before scheduling extraction; it does not wait for an extraction call. Shutdown leaves pending jobs available for a later worker. Failed extraction is retried up to the configured attempt limit. Capture excludes system messages, sanitizes text, converts multimodal content rather than copying image payloads.

### Trust and data model

Automatic extraction validates structured observations and accepts only workspace-scoped facts above the confidence threshold. Confidence is model-reported, not proof. Consolidation is local grouping and normalized-text deduplication, not semantic contradiction resolution; conflicting facts may coexist and need current evidence to resolve.

Authoritative topic files hold curated knowledge. Capture jobs and observation inbox/archive files support processing and provenance. A derived SQLite FTS index supports local search and can be rebuilt; lexical matching is used when FTS5 is unavailable. Retrieval and `memory_search`/`memory_get` read curated topics, not raw transcripts or historical snapshots.

Memory retrieval is explicit: parent and child agents use `memory_search` and `memory_get` against the local store. Background consolidation never inserts, replaces, or removes messages from the foreground prompt. Tool results are appended to normal conversation history, and are untrusted reference data. Search or index failures are reported by the tools rather than failing inference.

### Scopes and inspection

Session facts are markdown under `<session_id>/memories/` inside the session bundle (`~/.symphony/tui/sessions/v2/<session_id>/memories/` for the TUI, `~/.symphony/sessions/v2/<session_id>/memories/` otherwise). `MEMORY.md` is that session's record. Global preferences stay in `~/.symphony/memories/global/`, including `USER.md`. Nothing is written under the project's `.symphony/`. `/learning` separates this session's facts from global topics. Explicit tool edits may target global preferences; automatic extraction cannot select global scope or remove curated facts.

See the implementation owners in [`coding_agent/src/coding_agent/addons/learning/`](../coding_agent/src/coding_agent/addons/learning) and [`tui/screens/modals.py`](../coding_agent/src/coding_agent/tui/screens/modals.py). When changing the pipeline, update tests and [user-facing controls](user-guide.md#learning-and-memory); do not describe model-generated memory as trusted truth.

## Symphony Web

From a source checkout or an installed `symphony-code` wheel:

```sh
symphony web --workspace /path/to/project
symphony web --workspace /path/to/project --model local:my-model --port 8765
```

The command starts a FastAPI app under uvicorn on `127.0.0.1`, chooses an
available port by default, and opens the system browser. `--no-browser` prints
the launch URL instead. Keep that URL private: its fragment is a per-launch
capability. The frontend saves it in tab-scoped session storage and removes it
from the address bar. End users need Python and their existing provider setup;
Node.js is only required to develop or rebuild the frontend.
`SYMPHONY_HOME` can relocate configuration, sessions and ownership records when
the default user home is read-only.

Type a task into the composer to start a session; the first prompt creates it.
**New session** returns to that empty composer. Select a historical TUI session
in the sidebar to read it, then choose **Resume session** or simply send a prompt,
which resumes the session first. Web uses the same `JsonlPersistence` transcript,
context, and checkpoint APIs as the TUI. Prompts execute as `core_server` runs
on an in-process `CodingAgent` and `CoreHarness` per session. Existing
provider configuration, tools, approval policy, and deny rules apply. Questions
and approvals block until answered; cancellation uses the harness interrupt API.
The existing TUI UI and run loop are unchanged.

Each Web session the server opens holds one in-process `CodingAgent`, built
with `client="web"`, and one session lease (`claim_session`): an exclusive lock
per session, so several sessions run side by side in one process while the TUI,
headless runs, or another Web server cannot open the same one. The live registry
also detects older running TUI processes. A session held elsewhere is readable
but cannot be resumed (HTTP 409). Two browser tabs share the server's agent; a
prompt sent while a run is going waits behind it, on `core_server`'s per-session
run lock. A browser refresh does not stop execution. Closing the server stops
its runs, shuts its agents down and releases their leases; restart Web and
resume the persisted session to continue with a new prompt. An interrupted turn
is never silently rerun. Do not run older Symphony versions that lack lifetime
locks against the same session storage concurrently.

### Transport and security

Runs are `core_server`'s routes, mounted at `/api`: `POST /api/runs` starts a
run (`{message, session_id, model_id?, reasoning_effort?}`, 202 with its
`run_id`), `GET /api/runs/{id}` reads its status, `GET /api/runs/{id}/events`
streams its events as SSE, and `POST /api/runs/{id}/answer` and
`/interrupt` answer a question or stop it. `GET /api/models` is the model
catalog for the composer's picker. A run only reaches a session this server
holds; otherwise it is refused with 409 "Resume session first". Web's own routes
open and read sessions: `POST /api/sessions` (new) and
`/api/sessions/{id}/resume` take an optional `model`; `GET /api/sessions` lists
them; `GET /api/sessions/{id}` returns the saved transcript, its events and
children, and for a held session the session stream's `cursor` and the run in
progress (`running`, or empty). `GET /api/sessions/{id}/events` is a held
session's stream (409 when this server does not hold it).
`GET /api/sessions/{id}/checkpoints` lists the completed turns a fork can start
from, and `POST /api/sessions/{id}/fork` (optional `checkpoint_id`, from 1;
the latest when omitted) copies the session through that turn into a new one
and answers `{"event": "session_created", "payload": {"session_id",
"source_session_id", "checkpoint_id"}}`: 404 for an unknown session, 400 for a
checkpoint that has not completed. A prompt with images
goes to `POST /api/sessions/{id}/runs`, which stages them for the agent; when
the run queue is full it answers 503 with `Retry-After: 1`, as `POST /api/runs`
does, and removes the staged images.
`/api/info` names the workspace path and git branch.

The model and reasoning effort picked in the composer apply to each run: the
agent switches models through `select_model`, and an unknown model or an
effort the model does not support fails that run with its reason, leaving the
session usable. `core_server` caps a message at 32,000 characters (413).

The page follows the held session's stream, not each run's: every event the
session's agents emit, the background subagents' too, so a subagent that
outlives its parent run still reaches the page. Each event is a named SSE
event with `id: <session_id>:<hold>:<n>` and `data: {event_type, payload}`, the
same events `core_server`'s run streams carry, and each run's end is a `done`
event with `{run_id, status, error}`. A failed run's error reads
`Type: message`. `src/controlPlane.ts` maps the events the page renders to the
frames its reducer has always read (a `question_asked` also raises the
`input_requested` frame), and ignores repeated ids. `Last-Event-ID` or
`?after=<session>:<hold>:<n>` resumes a dropped stream. A bare or missing
cursor, a hold that does not match, or a position the stream no longer holds
answers 410, and the page reads the session afresh. A run's status comes only
from its root agent's terminal event, so a subagent's failure does not fail
the run.

History comes from the session's own saved transcript, never from replaying
runs (`core_server` forgets finished runs past its 1,024 most recent). The
stream keeps events from the start of the session's latest run: a page opened
during a run gets the history saved before it and the stream's cursor at its
start, and a page opened between runs gets the transcript and the current
cursor. The saved transcript covers everything through that in-memory cursor
(the live stream serves only later ids), so two identical events on either
side of the boundary each arrive once. The cursor is not written to disk: on
reopen the full journal is history and numbering starts again from 1. A cursor
the stream no longer holds answers 410, and the page reads the session
afresh. Closing the server (Ctrl-C)
closes every session stream before uvicorn waits for open connections, then
stops runs and releases leases. Restarting the server restores durable
transcripts, not token deltas.

The service has no remote-bind option. `coding_agent.web.guard` checks exact
Host, same-origin Origin and Fetch Metadata, and a random capability on every
API read/write, `core_server`'s routes included. Mutations require JSON and are
capped at 1 MiB (a prompt with images at the image limit). No CORS access is
granted. Responses set CSP, no-referrer and
nosniff headers; URLs are not logged. Artifact downloads are restricted to files
observed in successful `write_file` events inside the selected workspace and
served as attachments. HTML and SVG are not embedded as active documents.
This protects against untrusted websites, not local processes or malicious
browser extensions that can read your launch capability. Agent tools run with
your user permissions; the browser UI does not add a filesystem sandbox.

### Frontend and wheel pipeline

`coding_agent/web-ui` is a React/Vite application. All chat UI comes from
the published `@sarchauhan/chat@0.0.2` package with
`@sarchauhan/protocol@0.0.3` and `@sarchauhan/adapter@0.0.1`: the composer (`ChatComposer` inside
`ChatContextProvider`), message rendering (`MessageContent`, `MessageUsage`),
`LoadingState`, the model picker, and the read, patch, search, terminal,
artifact, and subagent widgets. `src/ThreadMentions.tsx` wraps the composer with
the `#` thread menu, which inserts the `handle` that `GET /api/sessions` returns;
`storage/threads.py` builds and resolves handles for both interfaces.
The session sidebar is the shadcn/ui `Sidebar`
(`src/components/ui`, Tailwind CSS v4 without preflight so the SDK keeps its
browser defaults). `src/theme/tokens.css` and `src/style.css` map shadcn variables and `--chat-*`
tokens for light and dark modes via `prefers-color-scheme`.

Symphony-specific glue stays in this app, not the SDK. `src/events.ts`
translates protocol frames and journals into SDK message parts: write results use
the SDK `{ artifact }` tool-output envelope, search hits become search results,
and usage/context events become `data` parts. `src/useChatAdapter.ts` implements the `ChatAdapter` that sends the composer's prompt (creating or resuming the session
first) and settles when that run ends. The composer's stop button interrupts
the run.

The Python server lives in `coding_agent/src/coding_agent/web` (`server.py`
builds the app, `backend.py` runs the sessions' agents as a `core_server`
`RunBackend`, `routes/` adds Web's own routes, `guard.py` the HTTP policy);
the frontend source is `coding_agent/web-ui` and its build output is never
committed. To review the UI without an agent or provider, run `npx vite` in `coding_agent/web-ui` and open `/demo/`; it mocks the
local API and plays a scripted run. The demo page is not part of the build.

```sh
uv sync --locked --all-packages --dev
cd coding_agent/web-ui
npm ci
npm test
npm run build
cd ../..
uv run --no-sync pytest coding_agent/tests/web
uv run --no-sync ruff check .
uv build --package symphony-code -o dist
# After installing the workspace wheels in an isolated virtual environment:
/path/to/venv/bin/python coding_agent/tests/web_wheel_smoke.py
```

The built frontend is never committed. The `symphony-code` wheel carries it as
package data: the package builds with hatchling, and its build hook
(`coding_agent/hatch_build.py`) runs `npm ci` and `npm run build` in `web-ui`
and ships `web-ui/dist` as `coding_agent/web/dist`. Building the wheel (or the
sdist's wheel, which carries the `web-ui` source) therefore needs Node.js and
npm; installing it does not. The installed `symphony web` serves the packaged
frontend, so it upgrades with the package (`uv tool upgrade`, `symphony update`
or `install.sh`) and there is nothing separate to download or roll back. A
source checkout or editable install serves `coding_agent/web-ui/dist`, running
`npm ci`/`npm run build` first if needed.

The browser integration test uses Playwright Chromium (system `chromium` when
available, otherwise `uv run playwright install chromium`); Chromium's sandbox
must be supported on the test host.

The frontend installs the published `@sarchauhan/{chat,protocol,adapter}` packages
from npm, pinned in `package.json` and `package-lock.json`. SDK upgrades take
effect when the frontend is rebuilt into a published `symphony-code` wheel.

HTTP tests run a local OpenAI-compatible model stub through the real agent,
so no provider keys or live model requests are required. They cover history,
file-writing tasks, approvals, the session stream and its replay, a background
subagent finishing after its run, history past forgotten runs, cancellation,
queued runs, a full run queue, ownership conflicts, two sessions running at
once, shutdown and request security. The browser test covers the compiled UI,
questions, multiple turns and refresh. Live provider behavior depends on the
user's configured provider and is not exercised by these tests.

### Session navigation

The sidebar supports title/ID search, pinned sessions, active/today/recent/older
sections, message counts, and explicit TUI ownership indicators. A session that
is open in the TUI is read only here. Pinning and collapse state are saved in
this browser; they do not rewrite session journals. Preferences are scoped to the
browser origin; use a stable `--port` to retain them across separate server
launches. `Cmd/Ctrl B` toggles navigation. Below 768px wide, navigation becomes a
modal drawer with contained keyboard focus, Escape dismissal, and focus returned
to the menu button.

**Settings** at the foot of the sidebar opens a shadcn/ui `Dialog` showing the
workspace path, git branch and default model, a toggle for the token usage line
under each reply, a control to clear pinned sessions, and the keyboard
shortcuts. Like pins, these preferences live in browser storage.

### Approvals and protocol 3 fields

An `input_requested` frame with `kind: "approval"` renders as an approval
card: the `detail` (or `question`), the `target`, the write size in `bytes`,
and one button per entry in `choices`, with `default` highlighted. A click
posts `{request_id, value}` to `/api/runs/<run>/answer`, which submits the
answer to the session's harness. Approvals are never sent as chat
messages.

Finished tool cards carry the protocol 3 facts on the tool output the SDK
widgets read: `exit_code`, `duration_ms`, `started_at` and `summary`. A bash
card is the terminal widget ("Ran"), with `tool_execution_output` chunks
split into stdout and stderr. Read, patch and search cards show the summary
counts. Subagent chunks are routed by `parent_call_id`, and `subagent_step`
adds the turn to the subagent card's title. The session journal stores these
fields, so a reloaded session (read from `GET /api/sessions/{id}`) shows the same
cards. Sessions recorded before protocol 3 omit the exit code, duration and
counts instead of inventing them.

## Publishing packages to PyPI

Symphony's GitHub Actions workflows publish four distributions: `symphony-core`, `symphony-harness`, `symphony-code`, and `symphony-server`.

### One-time trusted-publisher setup

On PyPI, sign in and open **Account settings → Publishing**. Add a GitHub pending publisher for each package. The publisher configuration must match the workflow exactly:

| Field | Value |
| --- | --- |
| PyPI project name | `symphony-core`, `symphony-harness`, `symphony-code`, or `symphony-server` (one publisher per package) |
| Owner | `Sarthakischauhan` |
| Repository | `symphony` |
| Workflow name | `publish-core.yml` for `symphony-core`; `publish-harness.yml` for `symphony-harness`; `publish-code.yml` for `symphony-code`; `publish-server.yml` for `symphony-server` |
| Environment name | `pypi` |

A pending publisher does not reserve the project name. PyPI creates the project on its first successful matching upload. Check that the names are available before the first release. In GitHub repository settings, create the `pypi` environment and protect it with required reviewers, so any publish job waits for Sarthak's approval before it runs. Do not create or share an API token: the workflow uses OIDC Trusted Publishing.

### Releasing

Bump package versions in `core_ai/pyproject.toml`, `core_harness/pyproject.toml`, `core_server/pyproject.toml`, and/or `coding_agent/pyproject.toml`, keep dependency constraints consistent, update `CHANGELOG.md`, verify CI passes on `main`, and publish a GitHub Release. PyPI versions are immutable (`skip-existing: true` skips already-uploaded files).

Package versions advance independently:

- **Core / harness / server only:** publish a GitHub Release with tag `symphony-core-v<version>`, `symphony-harness-v<version>`, or `symphony-server-v<version>`. Do **not** mark these as **Latest** (`install.sh` reads `/releases/latest`). Verify dependency releases on PyPI before releasing `symphony-code`.
- **Symphony Code:** publish a GitHub Release with tag `v<version>` (marked **Latest**). `publish-code.yml` verifies the version and builds the wheel (including `coding_agent/web-ui` via `npm ci && npm run build`); core and harness publish only if their versions also match the tag.

To test builds locally before releasing:

```sh
uv sync --locked --all-packages --dev
uv run ruff check .
uv run pytest -n auto
uv build --package symphony-core -o dist
uv build --package symphony-harness -o dist
uv build --package symphony-server -o dist
uv build --package symphony-code -o dist
```

Publisher workflows: [`publish-core.yml`](../.github/workflows/publish-core.yml), [`publish-harness.yml`](../.github/workflows/publish-harness.yml), [`publish-server.yml`](../.github/workflows/publish-server.yml), and [`publish-code.yml`](../.github/workflows/publish-code.yml). [`publish.yml`](../.github/workflows/publish.yml) builds all four distributions without uploading.
