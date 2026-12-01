# Symphony Web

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

## Transport and security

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

## Frontend and wheel pipeline

`coding_agent/web-ui` is a React/Vite application. All chat UI comes from
the published `@sarchauhan/chat@0.0.2` package with
`@sarchauhan/protocol@0.0.3` and `@sarchauhan/adapter@0.0.1`: the composer (`ChatComposer` inside
`ChatContextProvider`), message rendering (`MessageContent`, `MessageUsage`),
`LoadingState`, the model picker, and the read, patch, search, terminal,
artifact, and subagent widgets. The session sidebar is the shadcn/ui `Sidebar`
(`src/components/ui`, Tailwind CSS v4 without preflight so the SDK keeps its
browser defaults). `src/style.css` maps both shadcn variables and `--chat-*`
tokens onto one dark theme.

Symphony-specific glue stays in this app, not the SDK. `src/events.ts`
translates protocol frames and journals into SDK message parts: write results use
the SDK `{ artifact }` tool-output envelope, search hits become search results,
and usage/context events become `data` parts. A small `ChatAdapter` in
`src/main.tsx` sends the composer's prompt (creating or resuming the session
first) and settles when that run ends. The composer's stop button interrupts
the run.

The Python server lives in `coding_agent/src/coding_agent/web` (`server.py`
builds the app, `backend.py` runs the sessions' agents as a `core_server`
`RunBackend`, `routes.py` adds Web's own routes, `guard.py` the HTTP policy);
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

The frontend installs the published chat, protocol, and adapter packages directly
from npm, pinned in `package.json` and `package-lock.json`. Protocol `0.0.3`
supplies the artifact/subagent and usage/context helpers that were missing in
protocol `0.0.1` and `0.0.2`. Chat `0.0.2` depends on adapter `0.0.1`. No Git
checkout/build install hook or Vite compatibility alias is needed. SDK upgrades
take effect when this frontend is rebuilt into a published `symphony-code`
wheel; existing installs do not change merely because a new SDK package is published.

HTTP tests run a local OpenAI-compatible model stub through the real agent,
so no provider keys or live model requests are required. They cover history,
file-writing tasks, approvals, the session stream and its replay, a background
subagent finishing after its run, history past forgotten runs, cancellation,
queued runs, a full run queue, ownership conflicts, two sessions running at
once, shutdown and request security. The browser test covers the compiled UI,
questions, multiple turns and refresh. Live provider behavior depends on the
user's configured provider and is not exercised by these tests.

## Session navigation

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

## Approvals and protocol 3 fields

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
