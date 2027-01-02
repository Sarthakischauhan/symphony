# Changelog

## Unreleased

- **Breaking (SDK):** internal modules of `coding_agent` moved into layers. Names exported by `coding_agent` itself are unchanged; direct imports change:
  - `session`, `events`, `modules`, `workflow` and `widget_fields` are in `runtime` (`widget_fields` is `runtime.event_fields`), `child_threads` is `runtime.children`, `addons.recap` and `addons.title` are `runtime.recap` and `runtime.title`, and `default_addons` is in `runtime.default_addons`.
  - `addons.persistence`, `addons.artifacts`, `addons.inbox` and `stats` are in `storage`. `addons.learning.store` is `storage.memories`.
  - `addons.skills`, `addons.plugins` and `addons.manager` are `extensions.skills`, `extensions.plugins` and `extensions.user_addons`.
  - `policy` is `permissions`, `commands.catalog` is `config.catalog`, and `doctor` and `updates` are in `commands`.
  - `browser`, `tls` and `resources.usage` are `system.open_url`, `system.tls` and `system.usage`. `browser_runtime` and tool helpers such as `tools.bash_jobs` are in `tools.support`.

## 0.0.24

Release: `symphony-code` 0.0.24, `symphony-core` 0.0.17, `symphony-harness` 0.0.24. `symphony-server` stays at 0.0.5.

- Codex sends the system prompt as the first developer message in the input, so GPT-6.2 serves it from the prompt cache instead of billing it at the uncached input rate on every request.
- Addons can now hook into the run lifecycle, add their own system-prompt sections, and clean up when unmounted or reloaded. `api.hook(stage, handler, priority=..., fail_closed=...)` registers any harness hook (`before_model`, `before_tool`, `after_tool`, `after_turn`, …), `api.contribute_prompt(...)` adds prompt text, `api.on_close(...)` runs during reload and shutdown, and `api.on_child("share")` gives the addon to subagents. A hook that raises is isolated and reported in `/addons` instead of ending the run.
- SDK: `Tool.call_metadata(call_id)` supplies `ToolResult.metadata`, and `tool_execution_completed` events carry it. The coding tools report the bash exit code, the line a read or patch started at, and search hits this way.
- SDK: `CoreHarness.unregister_tool`, `register_addon`, `unregister_addon` and `unmount_addon` change tools and addons while a session runs, `EventSink(max_events=...)` bounds the stored event list, and MCP event subscriptions live in `core_harness.mcp_client.subscriptions`. The remaining `coding_agent.mcp_client` modules moved to `coding_agent.commands` and are removed.
- The terminal app names a session from its first completed turn with a short, tool-free side call and saves the title in the session manifest; the name appears in the terminal title and session lists. `title_enabled` and `title_model` control it.
- The terminal title uses a musical-score icon, and local iTerm2 sessions get the Symphony logo as their tab icon. `notifications.sound` (`bell`, `osc9`, `off`), `notifications.on_turn_end` and `notifications.on_approval` control the attention sound when a run ends or a question waits.
- A memory capture that returns more than eight observations keeps the eight most confident instead of rejecting the whole review and retrying until the job fails.
- Quitting a session now stops background bash jobs and settles their watchers before the harness closes, and a shutdown step that fails is logged instead of skipped. The terminal app stops its timers on exit, and screens and optional imports load on demand.
- A compaction summary request no longer lowers the terminal app's cache hit rate. The summary is sent once with the whole conversation, so its prompt was counted as uncached input and pulled the rate down after every compaction.

## 0.0.23

Release: `symphony-code` 0.0.23, `symphony-harness` 0.0.23. `symphony-core` stays at 0.0.16 and `symphony-server` at 0.0.5.

- The terminal app shows an `ask_user` question as a card above the composer, like an approval prompt: the question's header in the border, aligned choices and descriptions, checkboxes for a multiple-choice question, and its place in a series of questions. Its row in the conversation shows the question instead of the tool's arguments. Structured `questions` are asked in one multi-step form with a tab row (`← ✓ Database ▸ Features ○ Submit →`), Tab/←/→ navigation, a final Submit review step, and `(Recommended)` markers with the recommended choice highlighted by default; `ask_user` accepts `recommended` on each option and other hosts still receive one question event at a time.
- A memory capture whose summary runs past 400 characters is kept, with the summary shortened, instead of being thrown out and retried next run. The facts it found are saved.
- Background work that keeps finishing keeps the session going: there is no longer a cap of five automatic runs in a row. Automatic runs still stop after one that was cancelled, failed or hit a limit, until you send a message. `harness.inbox_wake_budget` is removed; a config that still sets it loads and ignores it.
- When a run is cancelled, fails or hits a limit, a message you queued is held and the notice says so, instead of sitting there silently.
- A background result that arrives while the session is idle starts its run again. On Python 3.12 and later the inbox dispatcher exited as soon as it started, so a finished job or a queued message sat waiting until you typed something.

## 0.0.22

Release: `symphony-code` 0.0.22, `symphony-core` 0.0.16, `symphony-harness` 0.0.22, `symphony-server` 0.0.5.

- The coding tools, Code Mode included, are now a bundled plugin, `coding-tools`, on by default. An agent profile gets all of them with one line, `plugins: [coding-tools]`, and `symphony plugins disable coding-tools` turns them off everywhere.
- Plugin tools cost one line instead of a full definition. `web_search`, `browser` and the tools of installed plugins are listed inside `codemode` with their arguments and a summary, and called from a script. `tools.help(name)` returns the full definition. A plugin sets `load: full` for a tool most runs need.
- A plugin manifest can describe its tools under `extensions.symphony.tools`: what a call does, for a host's permissions, and how to show it.
- A picture that a Code Mode script fetches, such as a screenshot, now comes back with the script's result.
- SDK: `CoreHarness.unlisted_tools` names tools that are left out of the model request but can still be called.
- Agent profiles have a `plugins` field: the plugins whose tools the profile gets, on top of `tools`.
- Code Mode's 60 seconds no longer count the time a script waits for a tool or for your approval. A slow approval used to end the script.
- Code Mode lists only the tools its agent has. A profile or subagent with fewer tools was told about all of them.

- A crash no longer loses tool results. Calls are saved before they run and each result as soon as it is ready. A call that was running is reported to the model as possibly half done. It used to disappear, so the model could repeat it.
- Stopping a run keeps the results that were already there, and says which calls were interrupted or never ran. They used to be dropped or labelled "not approved".
- `Esc` stops a run that is waiting for a foreground subagent. It used to stop only the subagent.
- A tool call from a reply that was cut off is not run, because its arguments may be incomplete. Anthropic, OpenAI and Gemini streams that end early are now recognized as cut off.
- Subagents come back after a restart, and `symphony --resume --continue` continues the ones that were working. `message_agent` can continue a subagent that failed or was cancelled. One that hits its turn limit returns what it had written.
- At most 6 background subagents run at once (`harness.max_background_children`); there was no limit before. A provider error in the main agent no longer stops them.
- A message or subagent result that was not saved to the conversation is delivered again instead of being lost. One that arrives on the last allowed turn no longer discards the answer.
- A `bash` timeout and a failed subagent are shown as failed instead of successful.
- `core-server --database PATH` keeps runs in SQLite and continues them after a crash or restart. Runs can start later (`start_at`), set timers, and wait for a webhook (`POST /signals/{token}`), which continues them once even if it is sent twice.
- SDK: `DurableRunBackend` works with any database through a `RunStorage` adapter. `SQLiteRunStorage` is included.
- `symphony-server[postgres]` adds `PostgresRunStorage`, and `core-server --database` accepts a `postgresql://` URL. Workers on several machines can then share the runs.
- SDK: `harness.recover()` continues a run after a crash, `Tool(replay_safe=True)` marks a tool that may be repeated, and `HarnessConfig` has `max_restarts`. Subagents now save to the parent's `PersistenceAddon` store. A stream that ends without its final marker no longer produces a `done` event.

- `symphony run` waits for its background subagents, and for `bash` jobs started with `on_close: "wake"`, before it ends. It used to stop them and exit 0.
- `symphony run` asks the model to finish a reply that was cut off. If the reply still isn't complete after 3 tries, the run exits 1 and `--resume --continue` picks it up. It used to exit 0.
- `symphony run` keeps trying for up to an hour when the provider can't be reached. It used to give up after about 7 seconds.
- "Context too long" errors from OpenAI Responses, Gemini and llama.cpp, and ones that arrive inside a stream, now lead to a compaction and a retry instead of ending the run.
- A model with an unknown context window now compacts: Symphony learns the window from the first request the provider refuses.
- A request shortened after a refusal keeps the system prompt, the first message and the summary. They were dropped once you had sent a second message.
- SDK: `HarnessConfig` has `wait_for_background`, `max_reply_continuations` and `max_outage_seconds`, all off by default. A context error inside a stream raises `RequestTooLargeError` instead of `RuntimeError`, and the error has `context_exceeded`.
- Compaction keeps what matters in long sessions. The model now summarizes the whole conversation, with any earlier summary in full, instead of a shortened copy that cut the earlier summary to 700 characters. Your messages stay word for word, and failed attempts get their own section.
- The summary request is a normal turn with one more message, so providers serve it from the prompt cache. Its tokens and cost now count toward the session and `harness.max_cost_usd`.
- `/autocompact`, or a click on the context usage in the footer, sets how full the context gets before it compacts. It is saved for later sessions.
- After a compaction the agent is told where the session's full history is and which subagents and jobs are still running.
- Compaction keeps at most 32 tool results or `harness.context_target_tokens` (now 40,000), whichever comes first. It used to keep 32 whatever their size.
- `read_file` shows the start of a line that is over its size limit. It returned nothing and pointed back at the same line.
- Messages kept through a compaction are no longer written to `messages.jsonl` again. An older Symphony that opens such a session does not see those messages after the last summary.
- `compaction.max_output_tokens` and `compaction.max_transcript_chars` are no longer read.
- SDK: `CompactionAddon` takes `prompt` and `history`. Its older options still work: setting `model_id`, `max_output_tokens`, `max_transcript_chars` or `system_prompt` sends the summary as a separate request, so another model can write it.
- SDK: `harness.ask(messages, instruction)` asks the model about a conversation without changing it, and `harness.set_compact_ratio(ratio)` changes when it compacts.

- OpenAI models with an API key get their earlier reasoning back between calls, as with a ChatGPT sign-in. It used to be dropped after every tool call.
- A session stays with one upstream provider on OpenRouter and Vercel AI Gateway, so its prompt cache is found again. The session id is sent as a hash.
- Qwen models on OpenRouter, and Anthropic models behind another base URL, now cache the conversation. Only the system prompt and tools were cached for the latter.
- One-hour Anthropic cache writes are priced at twice the input price. They were counted at the five-minute price.
- When a conversation holds too many pictures for a model, the oldest half is left out at once. Leaving out one with every new picture made the cache miss each time.
- Two runs that share a provider no longer swap request headers when one of them is retried.

## 0.0.21

Release: `symphony-code` 0.0.21, `symphony-harness` 0.0.21. `symphony-core` stays at 0.0.15 and `symphony-server` at 0.0.4.

- A conversation in the terminal app can watch events from an MCP server and act on them: `/mcp watch github issue.created repo=me/app -- suggest labels`. `/mcp events <server>` lists what a server can send, and `/mcp watching` and `/mcp unwatch` manage the list. It is saved with the conversation, which catches up when you open it again if the server kept the events.
- A run started by an event asks for the same approvals as any other, and Symphony waits for you after five automatic runs in a row. See [SECURITY.md](SECURITY.md) for what an event can start.
- SDK: `McpConnection.event_types()` and `McpConnection.watch()` in `symphony-harness` list and follow a server's events over push or polling, and resume from a cursor. This needs `mcp` 2.3.0 or later. A connection that dies is now shown as failed instead of staying connected.
- `symphony --help` lists the commands (`run`, `web`, `doctor`, `mcp`, …), not only the options.
- `symphony doctor` no longer reports a problem on a fresh install because `~/.symphony` does not exist yet. It still fails when the folder cannot be created.
- **Breaking:** the composer has five fewer slash commands. `/installed` is `/skills` or `/plugins`, `/addon` is the `/addon-authoring` skill, and `/clear` is `Ctrl+L`. The debug views `/perf` and `/session` are gone; the footer shows the prompt-cache hit rate and session files stay on disk. The hidden `/extensions` alias is gone too.
- Stdio hosts no longer list commands that only work in the terminal UI (`/login`, `/theme`, `/usage`, `/stats`, `/new`, `/fork`, `/quit`). Typing one says so instead of failing.
- `symphony skills list` and `/skills list` show notices for broken or shadowed skills, as `plugins list` already did.

## 0.0.20

Release: `symphony-code` 0.0.20, `symphony-core` 0.0.15, `symphony-harness` 0.0.20. `symphony-server` stays at 0.0.4.

- `symphony-harness` now compacts long conversations by default, keeps session history in memory, returns validated structured output, forks sessions, pauses for tool approval and resumes, and connects to MCP servers (`mcp_servers=` or `McpAddon`).
- The harness adds input and output guardrails, request and result hooks, per-tool timeout, enablement and error messages, a cost limit, partial results at a limit, a fallback model, and model settings (`ModelSettings`). Run usage totals cache tokens and cost.
- **Breaking (SDK):** tool schemas are built from the function's type annotations and arguments are validated before the call.
- **Breaking (SDK):** the MCP client moved from `coding_agent.mcp_client` to `core_harness.mcp_client`, and the compaction classes from `coding_agent.addons.compaction` to `core_harness`.
- Claude thinking is sent back during tool loops. Truncated and refused replies are reported instead of looking finished.
- New `model_settings` setting for temperature, `top_p`, output limit, tool choice, Anthropic cache lifetime and provider fields.
- A tool from an add-on that declares `requires_approval` now asks before it runs.
- `harness.max_cost_usd` and `harness.max_tokens` now include what subagents spend.
- `symphony run` keeps the partial answer at a run limit, and exits 1 at a limit or a call waiting for approval. ACP reports cost limits, truncated replies and refusals. The terminal UI says when it switches to the fallback model.
- Reloading in the terminal UI no longer leaves queued messages stuck, and a failed reload restores the previous settings.
- The reference guide has a [settings](docs/reference.md#settings) section with every configuration key and its default.
- ACP editors now receive **Allow for session** as a remembered choice (`allow_always`). It was sent as a one-time approval.
- Approval rules now apply to parsed bash commands instead of the raw text. In ask mode, comments, quoted flags and similar shell syntax could run a command without a prompt. A line now runs unprompted only when every command in it is allowed and each flag is on a read-only list.
- **Breaking:** test runners such as `pytest`, `npm test` and `uv run …` ask in ask mode, because they run code the agent can write. Set `approvals.allow_test_runners` to `true` to skip the prompt.
- **Breaking:** an approval rule with an invalid regular expression or an unknown tool name is now a configuration error. It was silently ignored. Use `addon:<tool>:*` for tools from an addon.
- `approvals.deny` rules now apply to subagents in interactive sessions. They only did in unattended runs.
- `approvals.deny` rules now cover tools such as `spawn_agent`, `search` and `codemode`, and match commands inside subshells, substitutions, `bash -c` and wrappers such as `env` and `sudo`.
- Changing files in `.git/` or a git config file asks first in ask mode, because git runs commands configured there.
- The terminal UI has a phone layout for terminals under 60 columns. The top bar shows the branch without its prefix and the model; the footer shows context and cost. Menus and the provider list use one line per item and describe only the highlighted one, pop-ups use the full screen with shorter footers, `/stats` shows recent weeks with one figure per line, and the welcome logo shortens to `SYM` in the same block lettering. The top bar now shows the model name without its provider at every width.
- Session cost no longer charges thinking twice on OpenAI models. `completion_tokens` now means all billed output on every provider, with `reasoning_tokens` a part of it. Gemini and Grok can report thinking separately, so their output counts now include it. Costs already saved with a session do not change.

## 0.0.19

Release: `symphony-code` 0.0.19, `symphony-core` 0.0.14, `symphony-harness` 0.0.19, and `symphony-server` 0.0.4.

- MCP servers can be reloaded in a running session, preserving explicitly configured tools and gateways.
- The `/stats` screen shows yearly usage, a heatmap, and most-used models; usage is reconciled from session journals. The footer shows session prompt-cache hit rate and resets it on model changes.
- The bundled `create-artifact` skill presents workspace files and supports website assets, linked pages, and archived snapshots.
- Invoke skills from the composer; the bundled `create-profile` skill creates agent profiles. ACP terminal authentication connects to the provider wizard.
- Doctor checks inbox database integrity and schema without moving databases from newer versions. Server configuration now forwards resource limits and handles subscription usage without a missing email.
- Turn recaps are delayed and replaced correctly, including after later runs; stopping a run settles unfinished tool widgets as cancelled and stops their animations.
- Removed retained session state and the harness shim. Codebase invariant checks and an instant end-to-end test suite were added.

- Steer from the keyboard: during a run, `Ctrl+Enter` sends a message into it, and `Enter` on an empty composer sends the oldest queued one. `↑` on an empty composer takes back the message you sent last for editing. The composer lists the queue and shows a steering message until the model has it.
- Steering and queued messages now use the session inbox that already delivers background results and wakes the agent. They are saved with the session, survive a restart, and are no longer lost when a run is cancelled or is just finishing. After a failed run the queue now pauses instead of continuing.
- **Breaking (SDK):** `UserInput` is replaced by `await harness.send(content, delivery="steer" | "queue")`. `InboxStore` implementations need `claim_item`, `redirect`, `withdraw` and `transfer`. The inbox database moves to schema 2, which older Symphony versions refuse to open.
- Editing a queued message keeps its images and pasted text.
- Stopping a run in Symphony Web now shows it as cancelled instead of failed. Every client now also reports a run stopped in its first moments as cancelled.
- Quitting while a run that Symphony started by itself was active could hang the terminal app. It now exits.
- Quitting right after resuming or forking a session no longer reports a crash while its history is still loading.
- Choose reasoning effort with a slider: press `Ctrl+T`, run `/effort`, or click the level now shown beside the model name in the top bar. Effort can change during a run, is saved with the session, and carries over to new ones. Switching to a model that lacks the level resets it to the default.
- Gemini's `minimal` effort level can now be selected.
- Models behind Vercel AI Gateway and OpenRouter now receive the reasoning effort a caller sets, and their reasoning text is streamed. Both were dropped. With no effort set, the model's own default still applies.
- Models behind Vercel AI Gateway and OpenRouter now get their own earlier reasoning back on each turn. It was thrown away, although DeepSeek requires it with tools and Reflection Beam rejects a second turn without it.
- Claude models now receive the reasoning effort you choose. It was accepted by `/effort` and Symphony Web but never sent. A request with an effort allows 64,000 output tokens instead of 8,192, because thinking counts toward that limit.
- A `bash` command that times out or is cancelled now kills every process left in its group, including children backgrounded with `&` whose shell had already exited.

## 0.0.18

Release: `symphony-code` and `symphony-harness` 0.0.18. `symphony-core` stays at 0.0.13 and `symphony-server` stays at 0.0.3.

- Checkpoint named agent workflow steps and review waits so workflows can recover after interruption.
- Enabled plugins can emit scoped events for the terminal and web interfaces.

- Replaced the standalone browser agent with a bundled build-verify plugin for the coding agent. It launches Chromium headless shell on demand, verifies local app flows, captures screenshots, and reports runtime diagnostics.
- Invoke a loaded skill from the composer with `/<skill>` or `/<plugin>:<skill>`. The turn must read that `SKILL.md` before acting. Up to six skills can lead one message. Built-in commands keep their names. A bundled `create-profile` skill writes a Symphony agent profile.
- Link another thread from the composer: type `#` in the TUI or Symphony Web, pick a thread, and the agent reads it with the new `read_thread` tool. `session/list` rows carry each thread's `handle`.
- Symphony Web no longer drops typed characters when a prompt wraps onto a second line.

## 0.0.17

Release: `symphony-code` and `symphony-harness` 0.0.17. `symphony-core` stays at 0.0.13 and `symphony-server` stays at 0.0.3.

- Code Mode is on by default. The model can send one Python script to `codemode` and Monty runs it, with top-level `await`, against the enabled workspace tools, including the MCP gateway. Each script gets a fresh worker, a 64 MiB heap, 60 seconds, 64 calls, and the usual tool approvals.
- The harness routes nested tool calls through the existing tool runner, so Code Mode calls keep the same limits, approvals, and events as direct calls.

## 0.0.16

Release: `symphony-code` and `symphony-harness` 0.0.16, `symphony-core` 0.0.13, and `symphony-server` 0.0.3.

- MCP support through the official MCP Python SDK: stdio, streamable HTTP and legacy SSE servers from `mcp.servers` in `config.json` (the Claude Code `.mcp.json` shape), with `${VAR}` expansion and OAuth sign-in. One `mcp` tool lists, describes and calls server tools, behind an approval prompt matched as `mcp:<server>/<tool>`. `symphony mcp add|list|remove|enable|disable|login|logout`, the `/mcp` panel, `MCP server › tool` cards in the transcript, and the `mcp_status` event.
- Session inbox and completion wakeups. A background `bash` job started with `on_close: "wake"`, and a finished background subagent, continue an idle session. Stopped and cancelled jobs do not.
- Turn recaps: a short idle summary under the answer, saved with the session and kept out of the model history.
- Account usage for ChatGPT and Grok subscriptions, shown in the TUI.
- A bundled `background-jobs` skill for long shell commands.
- Symphony Web: design tokens, workspace changes and files, a diff review modal, artifacts viewer, settings, context breakdown, and grouped work summaries.
- Packages were restructured. Import from the module that defines a symbol; internal package `__init__` files no longer re-export.

## 0.0.15

Release: `symphony-code` and `symphony-harness` 0.0.15, and `symphony-core` 0.0.12. `symphony-server` stays at 0.0.2.

- OpenRouter Claude and Vercel AI Gateway enable automatic prompt caching, and Grok uses conversation affinity. Provider usage events report cache writes and reads, and the performance report distinguishes unknown cache counts.
- The TUI stderr guard no longer blanks the screen. Textual draws to `sys.__stderr__` (fd 2); the guard now duplicates the real stderr and rebinds `sys.__stderr__` to that stream so the TUI paints, while fd 2 still goes to `/dev/null` so native writes and inherited children stay off the screen.

## 0.0.14

Release: `symphony-code` and `symphony-harness` 0.0.14, `symphony-core` 0.0.11, and `symphony-server` 0.0.2.

- Bound oversized model requests. Providers that reject a payload as too large raise `RequestTooLargeError`, and the harness retries with a smaller projection while keeping the stored conversation. Older inline images drop out of the request once it passes 20 MB.
- `read_file` bounds image requests and samples video instead of sending the whole file.
- Gemini tool calls get a unique id when the provider omits one, so a later call no longer overwrites an earlier card.
- Compaction runs off the message pump and stays on the banner above the composer, including on a subagent screen. Resuming a conversation restores its workspace.
- Thought timing runs from the turn start to the last thought text. A `config_changed` event shows as a short notice.
- Links, artifacts, and Symphony Web open through a local opener that leaves the terminal's stdio alone.
- Mermaid diagrams in the TUI are an optional `diagrams` extra (`termaid`). Install with `uv tool install 'symphony-code[diagrams]'` or `install.sh --diagrams`. Without it, a mermaid fence stays a code block.
- `symphony-server` depends on plain `uvicorn` instead of `uvicorn[standard]`, and caps FastAPI below 0.142. FastAPI 0.165 calls OpenTelemetry `get_logger` with three positional arguments, and `opentelemetry-api` 1.46 accepts one, so every request returned 500.
- Symphony Web follows the OS light and dark theme, ships only the Geist weights it uses, and keeps the message list from re-rendering the world on every keystroke.
- The installer runs `symphony doctor` after install and update. A self-update prints doctor and frontend-build output when those steps fail.

## 0.0.13

Release: `symphony-code` and `symphony-harness` 0.0.13, `symphony-core` 0.0.10, and `symphony-server` 0.0.1.

- Add session and subagent forking, artifact lifecycle tools, and the bundled Symphony Web frontend.
- Improve startup, the TUI, model context reporting, and OAuth token refresh.
- **Breaking:** sessions now use v2 storage; old sessions are not migrated. Voice mode, Langfuse, and the Jev critic were removed, and internal import paths changed.

### Detailed changes

Codebase reduction (breaking for anyone importing internals):

- Removed: voice mode (`/voice`, Ctrl+A), Langfuse tracing (`/langfuse`, the `langfuse` extra) and the Jev critic (`/jev`, `--jev`, `jev_decision`). Saved configs with `langfuse` or `evaluation` keys still load.
- `core_harness` is eight modules; import everything public from `core_harness` itself. `core_server` is `config`, `runs` and `app`; `openapi.json` is unchanged.
- `coding_agent` subpackage `__init__` files no longer re-export; import from the defining module. The stdio and ACP hosts are `coding_agent.protocols.stdio` and `.acp`; shared slash commands and session requests are `coding_agent.protocols.commands` and `.requests`.
- Sessions use format v2: `~/.symphony/sessions/v2/<id>/` holds `messages.jsonl`, `events.jsonl` and `session.json`. Sessions from earlier releases are no longer read or migrated, and the legacy `~/.symphony/protocols` state is ignored.
- Docs are three guides: `docs/user-guide.md`, `docs/reference.md` and `docs/developer-guide.md`.

First `symphony-server` release, 0.0.1:

- `GET /health` and the OpenAPI `info.version` report the installed package version instead of a hard-coded 0.4.0.
- An optional `RunControl` protocol, implemented by `InProcessRunBackend`, adds `POST /runs/{id}/answer` and `POST /runs/{id}/interrupt`. With it, a run's questions wait for an answer; backends without it keep their routes and behaviour.
- `RunManager` keeps at most `max_finished_runs` (default 1024) finished runs and drops idle session locks.
- `core-server --version` and repeatable `--cors ORIGIN`.
- `GET /models` reports each model's `contextWindow` when the core_ai catalog knows it.
- A run's status comes from its root agent's terminal event only; a subagent that shares the run's sink and finishes or fails does not change it. The root is the ``agent_id`` of the first unparented ``run_started``, so an event with no sender (bash output, a slash command) cannot become the root and hide the real agent's failure.
- `core_server/openapi.json` is committed and checked for drift in CI. `publish-server.yml` publishes `symphony-server` on `symphony-server-v<version>` tags, which the code publisher skips.

Symphony Web on `core-server`:

- `symphony web` serves `core-server`'s run routes. Each open session runs as an in-process agent instead of a stdio worker process, and several sessions run side by side in one server. A prompt sent during a run now waits for it instead of returning HTTP 409. API errors are `{"detail": ...}`.
- Each session holds its own lease (`claim_session`) instead of one module-global lock per process.
- The page follows each held session's event stream (`GET /api/sessions/{id}/events`), which stays open between runs, so a background subagent's output after its parent run ends still arrives. Event ids are `<session>:<hold>:<n>`; a bare or missing cursor, or one from a previous hold, answers 410. Each run's end is a `done` event; a failed run's error reads `Type: message`. History comes from the session's saved transcript, not from replaying runs. Only events of this session count toward the in-memory saved boundary (a child that shares the sink journals elsewhere). A prompt with images answers 503 with `Retry-After` when the run queue is full, and removes its staged images. Session streams close when the server begins to stop, so Ctrl-C does not wait out the graceful timeout. A held session's view uses an in-memory stream cursor: the saved transcript covers everything through that id, and the live stream serves only later ones, so identical events are not dropped or repeated. The cursor is not written to disk; on reopen the full journal is history and numbering starts again under a new hold. The stream drops retained events on the next publish rather than only when the next run starts.
- The web frontend ships only woff2 fonts.
- `symphony-code` depends on `symphony-server>=0.0.1` and its wheel carries the built web frontend. `publish-web.yml`, the `web-<version>.tar.gz` release asset, `symphony web --update`/`--rollback` and install.sh's web step are removed; Symphony Web updates with the package. `symphony stdio --client web` is removed. `publish-code.yml` fails early when the `core-server` version `symphony-code` requires is not on PyPI.

Boot and TUI speed:

- `symphony --version` and `symphony --help` answer before Textual, `core_ai` or the agent load. `--version` reads the installed `symphony_code-*.dist-info` name.
- The TUI paints and focuses the prompt before it builds the agent; keys typed meanwhile wait in the composer. The first paint loads no pydantic, `core_harness`, markdown-it, Pygments or httpx: the settings model loads with the agent (the saved theme name is read from `config.json` directly), the event sink and presenter are built with the agent, and the syntax theme and reasoning markdown load on first use. The slash-command manager, voice, onboarding, plugin discovery (unless a plugin theme is selected) and the Jev addon also load on first use.
- `core_ai` imports a provider only when `get_provider`/`build_default_registry` builds it, and every package export loads on first use (`import core_ai` no longer imports pydantic). The provider modules no longer call `load_dotenv(override=True)` at import, so library users of `symphony-core` must load their own `.env`. `symphony` (after `--version`/`--help`) and `symphony-browser` load the same file the import used to find, the nearest `.env` above `core_ai`'s providers (`core_ai/.env` in a checkout), through `core_ai.env_files`; `symphony-browser` then loads `~/.symphony/.env` without overriding the process.
- Pillow and textual-image are no longer dependencies of `symphony-code`. Pasted-image previews show the file name, pixel size, media type and byte size, read from the PNG, JPEG, GIF or WebP header (`core_ai.image_size.image_dimensions`). Pillow stays a workspace dev dependency for `drive_tui.py`.
- The transcript mounts only rows within one viewport height of the viewport. The rest wait unmounted in spacers that keep their height in the scroll range; shown message rows more than two viewport heights away unmount again 0.5 s after scrolling stops. Assistant markdown is parsed when a row is first shown. A late update to a restored tool card that has not been shown yet mounts it in its place, and rows that are part of a text selection are never unmounted.
- Claude turns report how full the context window is: the Anthropic provider sends one usage event per message with prompt, output and total tokens. It used to send the output count as a second event without a total, which reset the turn's measured prompt size to 0, so the TUI meter and the Web context row showed 0 tokens used. A null input or cache count in `message_delta` keeps the `message_start` count.
- Models listed by OpenRouter and the Vercel AI Gateway carry a context window: the one the router's listing reports (`context_length` / `context_window`), else the catalog window of the model a `creator/model` id names (provider `creator`, id `model`, exact match). Claude through either router no longer shows "context unknown".
- `coding_agent/benchmarks/boot_bench.py` (hyperfine) and `tui_pilot_bench.py` write median/p95 JSON from an isolated temporary `HOME` with no provider or `LANGFUSE_*` keys; CI uploads them as the `symphony-bench` artifact without gating on them. `tui_render_bench.py` no longer waits with `Pilot.pause()`.

## 0.0.12

Release notes for `symphony-code` 0.0.12, `symphony-harness` 0.0.11, and `symphony-core` 0.0.9.

- **Harness & provider hot paths:** Linear-time OpenAI message/response conversion, single `asyncio.timeout_at` per streamed turn instead of per-delta timer setup, faster mixed-duration parallel tool execution, and cached extension dispatch.
- **Session persistence:** Faster cold session resume without blocking the event loop, skipped redundant `metadata.json` / `listing.json` atomic fsync rewrites on intermediate lifecycle events, and fewer metadata disk reads per append.
- **TUI responsiveness:** Offloaded `AgentDashboard` (`Ctrl+B`) and `JobLogScreen` polling to background worker threads, added a 30-second TTL cache + `os.scandir` for workspace disk usage, reduced `/diff` card mount batch size with event-loop yields, and measured `content_size` in `SelectableStatic._update_fitted`.
- **Diagnostics:** Added `/performance` command and harness event timing instrumentation.

## 0.0.11

Hotfix for `symphony-code` 0.0.11 and `symphony-core` 0.0.8; harness remains at 0.0.10.

- Fix crashes in the subagent screen when file-changing tools complete.
- Require core 0.0.8, which includes model discovery, and check its availability in `symphony doctor`.

## 0.0.10 — 2026-11-25

Release notes for `symphony-code` and `symphony-harness`; core remains at 0.0.7.

- The TUI paints a streaming row or thought in place when its height does not change, and relayouts a tool header only when its text length changes. A tool card mounts in one batch, without its hidden collapsible title, and a folded tool group keeps a running tally instead of rescanning every call. Colors, rates, and the tail-follow animation are unchanged.
- Tool details open in a full-height drawer beside the transcript. Views depend on the tool (diff, split, output, content, arguments) and follow the active theme, including diff colors and syntax highlighting. A file read is numbered once, from the read's offset, and highlighted by its file type.
- An approval sits above the composer. Its title names the request, and "Always allow" says that it stops asking for anything this session.
- `--resume --continue` continues the latest interrupted or failed session from its saved conversation and checkpoint.
- A child agent inherits the parent's selected model unless its profile sets one.
- The TUI refreshes model metadata from the public models.dev catalog in a background process at startup. No credentials are sent. A failed refresh keeps the bundled catalog, and a listing still does not mean your account can use that model. The bundled Astra and Gemini catalog is updated.
- Learning extraction prefers user preferences, corrections, and decisions that the repository does not already record, and skips temporary status.

## 0.0.9 — 2026-11-24

Release notes for `symphony-code` and `symphony-harness`; core remains at 0.0.7.

- Named agent profiles configure subagents, which can receive messages and be
  monitored or continued through the background task dashboard.
- The TUI has a start screen with recent conversations, a redesigned context
  overview, and folded tool calls with descriptive group titles.
- `symphony doctor` checks the local installation and configuration.
- Ask-user questions and their TUI interaction are improved.
- Background shell jobs no longer block TUI turns.

## 0.0.8 — 2026-11-22

Hotfix for `symphony-code`; core and harness remain at 0.0.7.

- Unknown config fields, including nested fields, are discarded on load and removed
  when startup refreshes the config. Known settings still undergo validation.
- Partial `tools.bash` settings no longer crash legacy config migration.
- `symphony update` updates a PyPI uv tool install without reading the config.
  Users on older releases blocked at startup can recover with
  `uv tool install --upgrade symphony-code`.

## 0.0.7 — 2026-11-22

Release notes for `symphony-code`, `symphony-core`, and `symphony-harness` 0.0.7.

- each provider keeps one HTTP connection pool for its
  lifetime and reads SSE streams to the end after `[DONE]`, so back-to-back
  requests reuse a connection instead of a new TCP and TLS handshake.
  `BaseProvider.aclose()` and `ModelRegistry.aclose()` close it.
- OpenAI requests send a `prompt_cache_key` derived from
  the model, system prompt and tools; Anthropic requests mark the system prompt
  and the last tool with `cache_control`. `StreamEvent` reports
  `cache_read_tokens` and `cache_write_tokens` for OpenAI, Anthropic and
  Gemini, Anthropic `prompt_tokens` counts the whole prompt, and `turn_cost`
  bills cache reads and writes at their catalog rates.
- concurrent streams on a provider each get their own
  pooled connection. httpcore 1.0.9's pool handed one idle connection to every
  waiting request, so a burst of streams ran a few at a time over the
  connections left from the last burst; at 100 concurrent streams the first
  event arrived after about 3.6 s (median). `core_ai` now ships its own pool and
  keeps up to 100 connections warm until the 5 s keep-alive expiry.
  `httpcore>=1.0.9,<1.1` is a direct dependency of `symphony-core`, pinned
  because the pool overrides httpcore internals. With `HTTPS_PROXY`,
  `ALL_PROXY`, `NO_PROXY` or another proxy setting present, providers keep
  httpx's own transport so requests still go through the proxy.
- OpenAI reasoning parameters follow the model catalog's
  reasoning flag and effort levels instead of the `gpt-5` name prefix; an
  effort the model doesn't list is omitted.
- an OpenAI Responses `response.incomplete` stream
  reports its usage and then an `incomplete` event with `incomplete_reason`.
- the footer cost bills cached input at the cached rate.
- the TUI on exit and `symphony run` after its task close
  the providers' HTTP connections (`CodingAgent.shutdown()`).
- `bench/run.py` benchmarks the provider layer against a
  local mock (`--mock`) or the OpenAI API with a spend cap (`--live`).
- TUI responsiveness improves during streaming, session startup and resume; failures
  at startup are reported concisely.
- Plugins can ship color themes in a `themes/` directory: Claude-format `*.json`
  (as published by the claude-themes marketplace) and Symphony-format `*.toml`.
  `/theme` previews them live and `symphony themes list|use` manages them; the
  choice is saved as `theme` in `config.json` (default `"default"`). A
  `~/.symphony/theme.toml` still overrides it. ANSI themes use the terminal's palette.
- `theme.toml` is now read from `$SYMPHONY_HOME` as well as `~/.symphony`.

## 0.0.6 — 2026-11-03

Release notes for `symphony-code`, `symphony-core`, and `symphony-harness` 0.0.6.

- `symphony skills` and `symphony plugins` (and `/skills`, `/plugins`) install, list,
  remove, enable, disable and update skills and plugins from a path, git URL or
  marketplace. Plugins in the Codex, Claude and Cursor manifest formats load their
  skills; unsupported parts (agents, hooks, automations, MCP) are listed as skipped.
  Plugin addon code runs while the plugin is enabled.
- Skills are a catalog of name, description and `SKILL.md` path that the model reads
  with `read_file`; the `skill` tool is removed. `skills.max_context_tokens` (default
  6000) bounds the catalog, and each skill can be `on`, `name-only` or `manual`.
- Breaking: `plugins.entries` and `plugins.authorized_roots` are no longer read
  (`plugins.enabled` is the switch; installs live in `plugins/state.json`), and
  `SYMPHONY_PLUGIN_AUTHORIZED_ROOTS` is removed. The two config keys stay in the
  schema so a 0.0.5 `config.json` still loads. The old `schema_version`/`id`
  `plugin.json` is no longer read. Project `.symphony/skills` load without trust.
- `/new` clears the footer cost and context, the top-bar artifacts and background
  tasks, and stops the previous conversation's background jobs and subagents.
- The terminal title is "Symphony" and the process name is `symphony`.

## 0.0.5 — 2026-10-31

Release notes for `symphony-code`, `symphony-core`, and `symphony-harness` 0.0.5.

- The TUI shows estimated session cost in the footer, with a per-model breakdown;
  costs persist across session restoration. Estimates use catalog token prices,
  including cache and Gemini reasoning usage; models without prices contribute zero.
- The top bar lists session artifacts and live background task counts; the dashboard
  shows background tasks. Artifact capture excludes Vite and app project pages.
- The agent loads workspace `AGENTS.md` instructions (up to 8,000 bytes), asks
  for matching skills before acting, discovers nested skills and shared
  `~/.agents/skills`, and includes a model-picking skill. Tool descriptions and
  prompts now better match the available tools and encourage reporting what checks proved.
- Subagents default to a low-ranked model from the parent's provider when one is
  available, and requests for larger models are bounded by that selection.
- Coding-agent tools require an `activity` with nonempty `verb` and `reason`;
  the harness validates these fields before executing any tool whose schema
  requires activity. Tools without that requirement are unaffected.
- Gemini tool schemas inline references, and Gemini thought content stays out of
  assistant text. Reasoning summaries reset at stream-block boundaries, while the
  TUI maintains one live thought across reasoning snapshots.
- A saved model takes precedence over environment defaults.

- The model catalog drops ids the providers no longer serve. Gemini defaults to
  `gemini-3.8-flash`. Gemini 2.5, Deep Research, the computer-use preview,
  `gemini-3.5-flash`, and `gemini-3.7-flash` are excluded: new projects get HTTP 404,
  or a 400 that the model only accepts another API. Also dropped: shut-down OpenAI
  models (`gpt-4`, `gpt-4-turbo`, `gpt-4.1`, `gpt-4o`, `gpt-5`, `gpt-5.1`, `o1`),
  the Claude 4.5 generation, and Grok snapshots older than 4.5.
- Gemini image generation uses `gemini-3.1-flash-image`. `gemini-3.7-flash` accepted
  `responseModalities: IMAGE` and returned text only, so `generate_image` raised
  "provider returned no image data".

## 0.0.4 — 2026-10-27

`symphony-code` and `symphony-core` 0.0.4; `symphony-harness` stays at 0.0.1.

- Session artifacts: capture, version, and display HTML, CSV, JSON, and image outputs in the TUI and Symphony Web, with sandboxed previews.
- Security: use patched Node.js 22.23.4 in CI and web publishing; update certifi to 2026.10.19.
- `symphony-core` voice: `core_ai.voice` opens realtime voice sessions (PCM audio in and out
  plus typed events) on xAI Grok, OpenAI, Gemini Live and Vercel AI Gateway through
  `open_voice_session`, with per-provider TTS and STT. The voice catalog is generated by
  `scripts/generate_voice_models.py`: models.dev's realtime models and efforts first, then the
  provider specs for models models.dev lacks, voices and audio formats. Grok lists the 28
  voices of xAI's text-to-speech guide (or `GET /v1/tts/voices` with `XAI_API_KEY`).
- `symphony-core` voice: Sarvam AI. `open_voice_session` opens Sarvam's realtime
  speech-to-text (`saaras:v3-realtime`, `saaras:v4`; 24 input languages) as a
  transcription-only session, and `core_ai.voice.sarvam` adds `synthesize`
  (`POST /text-to-speech`) and `transcribe` (`POST /speech-to-text`). The new
  `SPEECH_MODELS` catalog lists Sarvam's TTS models (`bulbul:v2` 7 speakers, `bulbul:v3`
  37, `bulbul:v4-flash` 222; 11 languages) and STT models (`saaras:v3`, `saaras:v4`; 24
  languages), read from Sarvam's OpenAPI and AsyncAPI specs and its Voices guide.
  Gaps: Sarvam documents no realtime speech-to-speech model, so its sessions raise
  `SarvamResponsesUnsupported` for responses, history and tools; TTS streaming
  (`/text-to-speech/stream`, `/text-to-speech/ws`), cloned voices and the `linear32`
  input encoding are not implemented; models.dev lists no Sarvam speech model.
- `symphony-core` models: the registry is regenerated from models.dev and adds OpenAI
  `gpt-6.1-terra`.

## 0.0.3 — 2026-10-21

Fix release for `symphony-code`; `symphony-core` and `symphony-harness` stay at
0.0.1. Installs of 0.0.1 and 0.0.2 cannot update themselves to it: run
`install.sh` again, or `uv tool install --force symphony-code==0.0.3` followed
by `symphony web --update`, once.

- The startup update check ignored the `updates` block in
  `~/.symphony/config.json`: `"enabled": false` still checked and `"auto": true`
  still asked. Both settings now apply.
- The PyPI update check and the Symphony Web bundle download verify TLS with
  certifi's CA bundle as well as the system defaults. On uv-managed Pythons
  (the `install.sh` install on macOS) they failed with
  `CERTIFICATE_VERIFY_FAILED`, so no update was ever offered and
  `symphony web` could not fetch its assets.

## 0.0.2 — 2026-10-21

`symphony-code` only; `symphony-core` and `symphony-harness` stay at 0.0.1.

- Symphony Web: `symphony web [--workspace PATH] [--model PROVIDER:MODEL]
  [--port PORT] [--no-browser]` runs the coding agent in a local browser UI.
  A standard-library HTTP server on `127.0.0.1` drives one stdio worker per
  session, shares the TUI's session storage and locks, and applies the same
  providers, tools, approvals and deny rules. Requests need a per-launch
  capability token kept in the URL fragment. The frontend is not in the wheel:
  each GitHub release carries `web-<version>.tar.gz` and its `.sha256`, which
  `install.sh`, the self-update, and `symphony web --update` install under
  `~/.symphony/web/`. See the [Web guide](docs/developer-guide.md#symphony-web).
- `symphony web` serves the web bundle for the installed `symphony-code`
  release. A first run, or a run after `uv tool upgrade`, downloads and
  switches to the matching `web-<version>.tar.gz` before starting; the old
  bundle stays as `previous`. If the download fails, an installed bundle is
  still served. `symphony web --rollback` now pins its choice
  (`~/.symphony/web/pinned`) until the next `symphony web --update`.
- The `symphony` command routes `web`, `stdio`, `acp`, `bench` and `run`
  without importing the TUI or Textual.
- Stdio protocol 3 (`widget_fields` capability): tool events carry `call_id`,
  `parent_call_id`, output `stream`, and completion `exit_code` and `summary`;
  approvals carry `target`, `detail` and `bytes`; a derived
  `subagent_step` event follows each subagent turn. Bash reads stdout and
  stderr separately, and a non-zero exit is now a tool error. The TUI uses these
  fields and falls back to the old derivation for old sessions. The session
  journal stores the same fields, so reloads and `session/history` keep them.

## 0.0.1 — 2026-10-18

- Removed plan mode, its entry/exit tools, mode controls, saved-plan commands,
  and plan approval/build UI. There is no replacement planning gate; normal
  tool approval policies remain in effect. Legacy plan-mode sessions must not
  silently resume with write-capable tools. Planning can still be requested
  in ordinary conversation without a tool-restriction guarantee.

- Session facts are markdown in the session bundle (`<session_id>/memories/MEMORY.md`),
  not under the project's `.symphony/`. Global preferences stay in
  `~/.symphony/memories/global/`.
- Learning is on by default. A `~/.symphony/config.json` that only stores the
  old `"learning": {"enabled": false}` default is turned on and rewritten at
  launch. `--no-learning` still disables capture for that process. A learning
  block with any other key keeps the stored `enabled` value.
- `web_search` tool: searches the web through Exa's hosted endpoint with no
  account or key, and uses `EXA_API_KEY` when it is set. Each search asks for
  approval and shows the query (`approvals.require_for_web_search`); allow and
  deny rules match it as `web_search:<query>`. `tools.web_search.enabled:
  false` removes the tool. The bundled `addon-authoring`
  skill now looks up third-party API documentation with it.
- `symphony acp` is an Agent Client Protocol host (protocol version 1) for
  editors and other ACP clients: `initialize`, `session/new`,
  `session/prompt`, `session/cancel`, `session/update`, and
  `session/request_permission`, plus a `_symphony/steer` extension. It does
  not load earlier sessions, read images, or expose modes and slash commands
  yet. Approval questions now carry `tool_call_id`.
- Questions, approval state, and the cancel reason no longer live in the TUI.
  `question_asked` is a harness event emitted by the shared `HumanInteraction`
  port, so every host carries it (stdio keeps `input_requested` as an alias).
  The approval mode is state on `ApprovalAddon`; **Always allow** now also
  holds for stdio hosts, which used to be asked again on every call, and is
  announced as `config_changed`. `TextualEventSink` no longer takes
  `approvals` or has `set_approval_mode`. `run_cancelled` carries the TUI's
  reason (`user_cancel`, `quit`, `queued_send_now`).
- `CoreHarness.submit(op)` is the one inbound path for clients: `Interrupt`
  stops the active run and puts its reason on `run_cancelled`, `Answer`
  resolves a pending question, and `UserInput` adds a user message before the
  next model call. The TUI and the stdio host send these instead of cancelling
  the run task and resolving futures themselves. The stdio protocol gains a
  `steer` command and capability.
- `EventSink` separates watching from answering. `emit` now calls `deliver`
  and then every `subscribe` listener, so a second consumer can observe a run
  without wrapping the sink. Sinks override `deliver` instead of `emit`.
  `request_user_input` moved from the sink to `sink.interaction`
  (`InteractionPort`); `TextualEventSink.answer_user` moved with it. Approval
  behaviour is unchanged.
- Memory extraction requests the model's lowest advertised reasoning effort and
  an output cap of at least 8,192 tokens, so reasoning models no longer return
  empty captures. Stored `learning.max_output_tokens` values below that floor
  (the old 900 default) are raised and rewritten on launch. A provider stream
  reset now discards partial capture text. Empty or invalid extraction output
  logs a warning, shows a "memory capture" notice, and marks the job `failed`
  after three attempts instead of retrying silently every run.
- Cancel, run failures, and run limits use the same composer banner as a
  model switch. `update_banner` builds that banner from the event.
- Voice audio cleanup: leaving voice mode releases the microphone at once
  instead of when the 8 s recording cap runs out; recording waits on an event
  set from the audio callback instead of polling every 50 ms; a held realtime
  mic drops blocks in the callback without copying them or waking the loop;
  closing the TTS/realtime sockets no longer blocks the Textual loop (a new
  session waits for the old one on its own thread, and only app exit waits,
  bounded); a missing PortAudio library is reported as a voice error.
  `coding_agent/benchmarks/voice_bench.py` measures it with a fake microphone.
- Fixed voice shutdown races: cancelling pending TTS/realtime connections
  cleans up on the worker, and repeated closes do not interrupt it.
- The TUI stores its chats in `~/.symphony/tui/sessions`. Resume reads only
  that directory, so Zeron chats in `~/.symphony/sessions` never appear.
  Existing bundles tagged `client: tui` move across on first launch.
- Voice mode (`Ctrl+A` / `/voice`) keeps listening until you say **done** or
  press **Ctrl+A** again. Escape still cancels without starting a turn.
  Each transcribed utterance appears in the composer while you are still speaking.
- A voice question asks the same model call to end its answer with a
  `## Spoken summary`. Symphony dictates that section, and falls back to the
  opening of the answer if the model leaves it out. The section is removed
  from the chat and from the saved transcript. Typed turns stay silent.
- Voice activity now keeps the composer visible and blinks its rounded border
  between light and dark purple every 0.5 seconds instead of showing a sweep bar.
- Optional TUI voice input (`Ctrl+A` / `/voice`) records one utterance with
  xAI transcription and streams the coding agent's own text through a separate
  TTS websocket. Voice turns are explicitly scoped; typed turns and subagents
  stay silent. Added cancellation/startup/playback regressions and a
  voice call/protocol diagram.

- Replaced legacy Markdown memory and idle reflection with durable per-turn
  capture jobs, candidate observation inboxes, deduplicated workspace/global
  topics, and SQLite FTS5/BM25 recall. Automatic pre-model retrieval shares
  bounded recent-context/preference injection across parent and child turns.
  Added `memory_search`, `memory_get`, and Session/Global memory UI tabs; queued jobs survive
  shutdown. Old memory files are ignored rather than silently migrated.

- Sessions now own `~/.symphony/sessions/<session_id>/` bundles containing the
  append-only transcript, versioned metadata, checkpoints, content-addressed
  images, compaction history, memory operations and snapshots, session learning
  provenance, stdio state, and detached-run files. Legacy flat transcripts remain
  readable and migrate on access. `/session` inspects these artifacts in the
  TUI and stdio; `/learning` also displays workspace lessons.

- Sessions a live Symphony process still owns are recorded under
  `~/.symphony/active` and left out of `symphony --resume`. The picker only
  lists closed conversations. `/dashboard` opens a subagent-style list of
  those live agents with CPU, memory, and disk, sampled per OS.
- `symphony-browser` (workspace package `browser_agent`): a browser-use agent
  whose loop is `CoreHarness.run`. The goal is the user message. The chat
  model calls `observe_page`, `click`, `type_text`, `press_enter`,
  `select_option`, `scroll_down`, `scroll_up`, and `wait`; its final message,
  with no tool call, is `output_text`. Jev is not the policy: an evaluation
  model cannot emit a tool call. `--max-steps` is the harness turn cap.
  `symphony-browser "query"` starts from a DuckDuckGo HTML search
  (`https://html.duckduckgo.com/html/`), not Google, whose bot interstitial
  blocks a fresh Playwright Chromium. The command uses the configured chat
  provider and exits when none is configured.
- Headless `symphony bench` CLI plus `symphony-bench:latest` Docker image and
  a thin Harbor adapter (`bench.agent:SymphonyAgent`). Writes `workspace.patch`
  and `result.json`; Harbor's grader owns pass/fail.
- Mid-run control-plane events (after the user message, before the final
  output) are tagged `collected: true` in the JSONL journal when a run
  finishes. The TUI honours the sticky flag on resume by folding that work
  into the completed-run collection instead of replaying live cards.
- Session updates such as model, effort, provider, and compaction now appear
  in a transient composer overlay with a `ctrl+q` quit hint, matching the
  interrupt confirmation card instead of a transcript notice.
- The completed-run collection in the TUI is now an unbracketed past-tense
  Claude-style verb plus duration, for example `Stargazed for 2m 2s`, instead
  of `[ Cooked … ]`. Live churning status uses matching spinner words such as
  `Stargazing` and `Noodling`.
- `symphony-core` registers OpenRouter (`OPENROUTER_API_KEY`) and Vercel AI
  Gateway (`AI_GATEWAY_API_KEY`) as OpenAI-compatible Chat Completions
  providers. Model slugs like `openai/gpt-4o` are discovered from `/models`
  at registry build. Vercel evaluation models such as `typesafe-ai/jev` use
  the Gateway protocol (`POST /v4/ai/evaluation-model`), not the OpenAI-compatible
  `/v1` base. Chat completions stay on `/v1/chat/completions`.
- Optional `LangfuseAddon` on `symphony-code` records the conversation sent
  each model turn, plus tools and compaction, when `LANGFUSE_PUBLIC_KEY` and
  `LANGFUSE_SECRET_KEY` are set. `/langfuse` saves keys and installs the
  optional SDK if it is missing. In the workspace, install the optional SDK with `uv sync --package symphony-code --extra langfuse`. Disable with `"langfuse": {"enabled": false}`. Observation
  input/output (run task, turn text and tool calls, tool arguments, and final
  `output_text`) is redacted before it leaves the process. Root spans no longer
  pass `session_id` into Langfuse v4 `start_observation` (that TypeError was
  swallowed and produced zero traces).
- Optional Jev critic mode on `symphony-code` (`--jev` / `/jev`). Findings
  plus a per-action in-thread critic note: the chat model is unchanged, scores
  do not rewrite the task, honour / auto-follow-up stays
  off, and provider errors fail open. Off by default.
- `/provider` and first-run onboarding can sign in with a ChatGPT (Codex),
  Claude (`claude setup-token` or browser code), or xAI (device code)
  subscription. Tokens live in `~/.symphony/oauth/` and are used when no
  API key is set. API keys still work. ChatGPT OAuth calls the Codex
  backend (`store: false`, typed Responses input). xAI OAuth calls
  `https://cli-chat-proxy.grok.com/v1`; `XAI_API_KEY` still uses `api.x.ai`.

## 0.1.0 — first public release

This section records historical release behavior, including features since removed.

The 0.1.0 project release included distributions named `symphony-core`,
`symphony-harness`, and `symphony-code`. This history does not guarantee that
the packages are currently installable from PyPI; check the current
[installation guide](docs/user-guide.md#install-symphony). `core-server` was
kept in the workspace and was not part of that release.

### symphony-core

- OpenAI (Responses and Chat Completions, plus `gpt-image-*`), Anthropic
  Messages, Gemini `streamGenerateContent`, Grok Chat Completions.
- Shared `Message` / `StreamEvent` contract, including `reasoning_delta` and
  retry on 429, SSL MAC, 5xx, and connection errors.
- Checked-in model catalog from models.dev. Install and build do not refresh it.

### symphony-harness

- Multi-turn tool loop with run caps (turns, tools, runtime, tokens).
- Event sink (`EventSink.emit`) plus compaction. Persistence and spawn
  are add-ons. Cancel a run by cancelling the `asyncio.Task`.
- Tools run unless a `before_tool` add-on denies them. `symphony-code`
  mounts `ApprovalAddon`; the harness does not authorize tools.
- Subagents, parallel tool calls, keep/drop compaction planner.

### symphony-code

- Workspace tools: `read_file`, `write_file`, `patch`, `search`, `bash`,
  `generate_image`, `ask_user`, `spawn_agent`.
- Textual TUI, plan mode, JSONL sessions under `.sessions/`.
- Approval policy lives in `coding_agent.addons.approvals`; the TUI only renders the
  question. Children still run without per-tool prompts (see `SECURITY.md`).
- Post-run learning into `.symphony/learning/lessons.jsonl`.

### Known limits in 0.1.0

- Compaction still rewrites the stored conversation. The user-facing TUI hides
  compacted context; a later change will keep the full log and project a
  compact view to the model.
- No skill/plugin loader. Add-ons are attached in Python.
- Learning is a bounded lesson log, not durable retrieval memory.
- `core-server` has no authentication and does not answer `ask_user`.
- File tools are not jailed to the launch directory. Relative paths start
  there; absolute and `~` paths are allowed. `bash` is not a sandbox.
