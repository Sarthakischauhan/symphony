# Reference

## Command-line reference

Install Symphony using the [installation guide](user-guide.md#install-symphony). Examples using `uv run --package symphony-code symphony` run from a source checkout; replace that prefix with `symphony` when using an installed command. For the common interactive workflow, start with the [quickstart](user-guide.md#your-first-coding-task).

### `symphony` terminal UI

The default command opens Symphony Code. `symphony-code` and `coding-agent-tui` are aliases.

```sh
uv run --package symphony-code symphony [options]
```

| Option | What it does |
| --- | --- |
| `--workspace PATH` | Choose the project working directory (default: current directory) |
| `--model ID` | Select a `provider:model` id; overrides the profile model |
| `--profile NAME` | Load a named agent profile (also supported by `symphony run`) |
| `--resume` | Choose a saved session |
| `--resume --continue` | Continue the most recent headless session, unattended, if it was interrupted, failed, or ended on a cut-off reply; see [recovery](#recover-an-interrupted-headless-run) |
| `--unattended` | Run without human prompts; see [Security](../SECURITY.md) |
| `--no-learning` | Disable automatic learning for this process (learning is on by default) |

Daily controls are in the [TUI guide](user-guide.md#use-the-terminal-interface); interactive commands are in the [slash-command reference](#slash-commands).

### `symphony run`: headless coding run

`symphony run` requires `--unattended`: it automatically handles approval prompts and human questions. Read the [security warning](../SECURITY.md) before using it.

```sh
uv run --package symphony-code symphony run --unattended "Fix the failing test" \
  --workspace /path/to/project [--detach] [--model PROVIDER:MODEL]
```

The foreground command prints a session ID, progress and the final response. It exits 0 when the run returns a complete reply, or 1 for missing provider credentials, a raised run error, a run limit, a reply that stayed cut off or was refused, or a tool call waiting for approval; success does not establish that the task or tests passed. At a run limit such as `harness.max_cost_usd`, it prints the text produced so far before the reason. `--profile NAME` selects a profile and `--session-id ID` selects the session to write.

Because nobody is there to step in, a headless run:

- **Waits for background work.** It ends only when its subagents, and the `bash` jobs started with `on_close: "wake"`, have finished and the agent has read their results. Jobs started with `"notify"`, such as a dev server, are stopped when the run ends.
- **Finishes cut-off replies.** If the model hits its output limit or the response breaks off, Symphony asks it to carry on, up to 3 times in a row (`harness.max_reply_continuations`).
- **Sits out outages.** If the provider cannot be reached after its own retries, Symphony tries again for up to an hour (`harness.max_outage_seconds`), at most a minute apart. With `harness.fallback_model_id` set, it switches to that model instead.

`--detach` starts a background process and prints its pid, log path, and session id. It returns after spawning, **not** after the task succeeds. Inspect the printed log for progress and errors; the session directory also contains `run.json` with the pid, workspace, command and start time. Stop the process with `kill <pid>`; it is not managed by a daemon service. Treat logs and metadata as private: they can contain prompts, code and command arguments. Headless sessions are stored under `~/.symphony/sessions/v2/`, separate from the TUI session picker.

#### Recover an interrupted headless run

```sh
symphony --resume --continue --workspace /path/to/project
```

This does not open the interactive picker: it automatically continues **unattended**, so tool approvals are automatic and deny rules still apply. It checks only the most recent session in the headless session store; if that session has no running or failed checkpoint and its last reply was not cut off, it prints `nothing to continue` and exits 0 rather than searching older sessions. It refuses to continue while the recorded detached process is alive. It attempts to stop background process groups recorded in the checkpoint before continuing the saved conversation. Subagents that were working continue as well. A tool call that was running is not repeated: the agent is told that it may have partially run. Specify the original workspace explicitly: this command uses `--workspace` (or the current directory), not the saved workspace. `--model` can override the model; `--profile` is not supported with continuation. Review the workspace and log before and after recovery, especially if interrupted operations may have left partial changes.

### `symphony skills` and `symphony plugins`

Manage skills and plugins without starting the TUI. A source is a local path, a git URL with an optional `@ref` (`https://github.com/o/r@v1`), `owner/repo` (GitHub), or for plugins `plugin@marketplace`. Installing copies files; it never runs plugin code. Exit code 0 on success, 1 on any error. The same commands exist as `/skills` and `/plugins` in the TUI and stdio.

```sh
symphony skills add owner/repo [--project] [--path DIR]
symphony skills list | remove NAME | enable NAME | disable NAME | update [NAME]
symphony skills mode NAME on|name-only|manual|default

symphony plugins add SOURCE [--path DIR]
symphony plugins list | remove NAME | enable NAME | disable NAME | update [NAME]
symphony plugins marketplace add SOURCE | list | update [NAME] | remove NAME
```

| Command | What it does |
| --- | --- |
| `skills add` | Install every `SKILL.md` under the source into `~/.symphony/skills/<name>`, or `.agents/skills/<name>` in the project with `--project` |
| `skills mode` | Set one skill's catalog mode; see [configuration](user-guide.md#skills-and-plugins) |
| `skills list` | Name, mode, token cost, origin and path of each skill, plus the catalog total against `skills.max_context_tokens` |
| `plugins add` | Install into `plugins/cache/<marketplace>/<plugin>/<version>/` and print the skills added and every unsupported part skipped |
| `plugins enable` / `disable` | Load or stop a plugin's skills and addon. Enabling a plugin lets its addon code run |
| `plugins marketplace add` | Register a catalog (`.agents/plugins`, `.claude-plugin` or `.cursor-plugin` `marketplace.json`) |
| `update` | Fetch again from the recorded source and keep the plugin's enabled state |

Details and what loads: [skills and plugins](developer-guide.md#skills-and-plugins).

### `symphony mcp`

Manage the [MCP servers](user-guide.md#mcp-servers) under `mcp.servers` in `config.json`. Nothing here loads the TUI.

```sh
symphony mcp list [--timeout SECONDS]
symphony mcp add NAME [--env KEY=VALUE]... -- COMMAND [ARGS...]
symphony mcp add NAME --url URL [--transport http|sse] [--header "KEY: VALUE"]... [--no-oauth]
symphony mcp remove|enable|disable NAME
symphony mcp login NAME [--timeout SECONDS]
symphony mcp logout NAME
```

| Command | Action |
| --- | --- |
| `list` | Connect to every enabled server and print its state, error and tool names |
| `add` | Add or replace a server: a stdio command after `--`, or a remote `--url` |
| `remove`, `enable`, `disable` | Delete a server, or switch it on or off without deleting it |
| `login` | Run the OAuth sign-in in your browser and save the tokens |
| `logout` | Delete the saved OAuth tokens for a server |

### `symphony themes`

List the themes your plugins provide and choose one. Choosing saves `theme` in `config.json`; Symphony applies it at the next start, or at once with `/theme`. See [themes](user-guide.md#themes).

```sh
symphony themes list
symphony themes use NAME|default
```

### `symphony doctor`

Check the Symphony install and repair what can be repaired. It never loads plugin, skill or addon code.

```sh
symphony doctor [--fix | --check] [--offline] [--workspace PATH]
```

It reports one line per check: ✓ fine, · worth knowing, ! warning, ✗ broken. In a terminal it then offers to apply every available fix. Without a terminal it only reports, and `--fix` applies the fixes without asking. `--check` only reports. `--offline` skips the PyPI update check. Exit code 1 means something is still broken.

| Check | What a fix does |
| --- | --- |
| Install | Offers the newer PyPI release with `uv tool install` (the same step as `symphony update`); names TLS certificate failures |
| Config | Renames a `config.json` that does not load to `config.json.broken-<time>` and writes defaults; resets a theme no enabled plugin provides |
| Theme | Renames a `~/.symphony/theme.toml` that does not load, so the built-in theme applies |
| Sign-in | Renames an unreadable OAuth token; an expired one that cannot refresh asks you to run `/login` |
| Secrets | Restricts `~/.symphony/.env` and OAuth tokens to your user (`chmod 600`) |
| Sessions | Removes records left by crashed sessions and unfinished writes older than an hour, and tidies unused lock files once they pile up |

It also reports, without changing anything, whether `~/.symphony` (or `SYMPHONY_HOME`) is usable, the Python version, configured providers, skill and plugin problems, whether `git` and `ripgrep` are on `PATH`, and terminal color support. A replaced file is renamed, never deleted.

### Other commands

#### `symphony bench`

Headless benchmark run. It writes `workspace.patch` and `result.json`; exit 0 means the agent finished, not that an external grader accepted the result.

```sh
uv run --package symphony-code symphony bench \
  --workspace /testbed --instruction instruction.md
```

Set options with `--model`, `--max-turns`, `--timeout`, and `--personality`. Defaults may come from `bench/config.toml`. The [bench README](../bench/README.md) describes the Harbor adapter.

#### `core-server`

```sh
uv run --package symphony-server core-server [--host HOST] [--port PORT] [--database PATH_OR_URL] \
  [--model PROVIDER:MODEL] [--system-prompt TEXT] [--cors ORIGIN ...] [--version]
```

It binds to `127.0.0.1:8000` by default. `--database` stores runs in a SQLite file or a `postgresql://` database and continues unfinished ones after a restart; see [durable runs](developer-guide.md#durable-runs). Repeat `--cors ORIGIN` to allow each browser origin; with none, cross-origin requests are refused. `--cors '*'` is rejected, because the server has no authentication. `--version` prints `core-server <version>`. The server has no built-in authentication; see the [server guide](developer-guide.md#core-server) before exposing it.

### Protocol hosts

These commands expose agent protocols over stdio for editor or process integrations. stdout is protocol data; do not mix application logs into it.

#### `symphony stdio`

```sh
symphony stdio --workspace /path/to/project [--session-id ID] \
  [--model PROVIDER:MODEL] [--unattended]
```

A host sends JSONL `run` frames and receives `ready`, event, input-request, and `done` frames. Answer requests by id; use `interrupt` to cancel and `steer` to inject user input. The transport owns one active turn at a time. A `model/list` request returns models for configured providers. Run frames may include up to eight absolute image attachments. The [stdio protocol section](#stdio-protocol) documents the frame contract.

#### `symphony acp`

```sh
symphony acp [--model PROVIDER:MODEL] [--unattended]
```

Starts the [Agent Client Protocol](https://agentclientprotocol.com) host (protocol version 1). It accepts new sessions and prompts, streams session updates, requests permission, and supports cancellation. It does not restore earlier sessions or accept image prompts. See [acp.py](../coding_agent/src/coding_agent/protocols/acp.py) for mappings and limits.

### Repository checks

From the repository root, run `uv sync`, `uv run pytest`, and `uv run ruff check .`. See [AGENTS.md](../AGENTS.md) for development conventions.

### Symphony Web

`symphony web [--workspace PATH] [--model PROVIDER:MODEL] [--port PORT] [--no-browser]`
starts the local browser interface using the existing coding agent and TUI session
storage. See the [Web guide](developer-guide.md#symphony-web) for operation, security,
and frontend/wheel build instructions.

## Slash commands

Type `/` in the Symphony Code composer to discover commands. Select a suggestion with Tab or Enter. Commands not relevant to your current session or provider may not be available.

| Command | Action |
| --- | --- |
| `/model [id]` | List configured models or switch the active model |
| `/login [name]` | Add or switch provider credentials (`/provider` remains an alias) |
| `/usage` | View provider-reported account usage; Ctrl+R refreshes |
| `/stats [year]` | View yearly token usage, an activity heatmap, and streaks |
| `/effort [level]` | Open the effort slider, or set a level directly, when the model supports it |
| `/personality [id]` | Choose a prompt personality |
| `/theme [name]` | Preview and choose a color theme from plugins; with a name, switch directly |
| `/mcp [reload \| login\|logout\|reconnect <server>]` | With no argument, open the MCP servers panel (`r` reconnect, `l` sign in, `x` sign out); `reload` fetches MCP servers saved since startup; other actions run on one server |
| `/mcp events <server>` | List the events a server can send, with their filters |
| `/mcp watch <server> <event> [key=value ...] [-- what to do]` | Start a run in this conversation when the event arrives (terminal app only). See [watch events](user-guide.md#watch-events-from-a-server) |
| `/mcp watching`, `/mcp unwatch <id or event>` | List what this conversation watches, or stop watching it (terminal app only) |
| `/skills [command]` | `list` (default), `add <source>`, `remove`, `enable`, `disable`, `mode <name> on\|name-only\|manual\|default`, `update [name]`; with no argument opens the installed screen (skill state and token cost, plugin state, skipped parts, notices) |
| `/plugins [command]` | `list` (default), `add <source>`, `remove`, `enable`, `disable`, `update [name]`, `marketplace add\|list\|update\|remove`; with no argument opens the installed screen |
| `/compact` | Summarize older conversation context |
| `/autocompact [percent\|off]` | Open the auto-compact slider, or set the threshold directly |
| `/context` | Inspect context usage |
| `/status` | Show session and model information |
| `/learning` | Browse curated memory topics and pending captures |
| `/dashboard` | Show active Symphony agents |
| `/diff` | Inspect the workspace diff |
| `/new` | Start a fresh conversation |
| `/fork` | Copy this conversation through its latest completed turn into a new session |
| `/reload` | Reload provider environment, skills, plugins, user addons, and MCP servers ([guide](developer-guide.md#user-addons)) |
| `/addons` | List loaded and failed user addons |
| `/help` | Show available commands and invocable skills |
| `/<skill> [request]` | Force a loaded skill for this turn. Plugin skills are `/<plugin>:<skill>`. Up to six may lead one message. Commands such as `/skills` keep their names |
| `/quit` | Exit the application (`/exit` also works) |

`/login`, `/theme`, `/usage`, `/stats`, `/new`, `/fork` and `/quit` work only in the terminal UI. Stdio hosts do not list them. To write a user addon, use the bundled `/addon-authoring [request]` skill.

`/skills` and `/plugins` take the same arguments as `symphony skills` and `symphony plugins` and reload the running session after a change (they are unavailable while a turn is running). The installed command and TUI keyboard controls are documented in the [CLI reference](#command-line-reference) and [TUI guide](user-guide.md#use-the-terminal-interface).

## Settings

Every key in `~/.symphony/config.json`, with its default. Nest the parts of a dotted key: `tools.bash.max_timeout_seconds` is `{"tools": {"bash": {"max_timeout_seconds": 300}}}`. `null` means no limit unless the table says otherwise. See the [user guide](user-guide.md#configure-symphony-code) for how the file is loaded.

### Approvals

See [tool approvals](user-guide.md#tool-approvals) for the rule syntax. A tool from an add-on that declares `requires_approval` asks too, unless an `allow` rule matches it or `mode` is `always_allow`; `symphony run` cannot answer and stops with exit code 1.

| Key | Default | Meaning |
| --- | --- | --- |
| `approvals.mode` | `"ask"` | `ask`, or `always_allow` to run everything that no `deny` rule matches |
| `approvals.allow`, `approvals.ask`, `approvals.deny` | `[]` | Rule strings |
| `approvals.rules` | `[]` | The same rules as objects |
| `approvals.use_default_rules` | `true` | Run built-in read-only commands without a prompt |
| `approvals.allow_test_runners` | `false` | Run test runners without a prompt |
| `approvals.require_for_bash` | `true` | Ask before other bash commands |
| `approvals.require_for_overwrite` | `true` | Ask before replacing an existing file |
| `approvals.require_for_broad_patch` | `true` | Ask before a patch that replaces every match or a long passage |
| `approvals.broad_patch_chars` | `400` | Replaced text longer than this makes a patch broad |
| `approvals.require_for_web_search` | `true` | Ask before a web search |
| `approvals.require_for_mcp` | `true` | Ask before an MCP tool call |
| `approvals.require_for_browser` | `true` | Ask before opening a local browser origin |
| `approvals.allow_answers` | `["y", "yes", "a", "allow", "allow once"]` | Typed answers that count as **Allow once** |

### Tools

| Key | Default | Meaning |
| --- | --- | --- |
| `tools.codemode` | `true` | Enable [Code Mode](user-guide.md#code-mode) |
| `tools.bash.default_timeout_seconds` | `30` | Timeout when the model sets none |
| `tools.bash.max_timeout_seconds` | `120` | Longest timeout the model can ask for |
| `tools.bash.max_background_seconds` | `3600` | Longest a background job can run |
| `tools.bash.max_output_bytes` | `32000` | Output kept from one command |
| `tools.read_file.max_text_bytes` | `32000` | Text returned by one read |
| `tools.read_file.max_image_bytes` | `8000000` | Larger images are re-encoded |
| `tools.search.default_max_results` | `100` | Matches returned when the model sets no limit |
| `tools.search.default_max_line_chars` | `240` | Characters shown per matching line when the model sets no limit |
| `tools.search.binary_sniff_bytes` | `8192` | Bytes checked to skip binary files |
| `tools.web_search.enabled` | `true` | Offer the `web_search` tool |
| `tools.web_search.default_max_results` | `5` | Results when the model sets no limit, from 1 to 10 |
| `tools.web_search.timeout_seconds` | `20` | Request timeout |
| `tools.web_search.max_output_chars` | `12000` | Text returned by one search |

### Runs and context

| Key | Default | Meaning |
| --- | --- | --- |
| `harness.max_turns` | `null` | Model turns in one run |
| `harness.max_tool_calls` | `null` | Tool calls in one run |
| `harness.max_runtime_seconds` | `null` | Length of one run |
| `harness.max_tokens` | `null` | Tokens used by one run |
| `harness.max_cost_usd` | `null` | Catalog-price cost of one run |
| `harness.fallback_model_id` | `null` | `provider:model` to use when the run's model stays unavailable |
| `harness.max_outage_seconds` | `null` | How long to keep trying when the provider cannot be reached. `null` is 1 hour in `symphony run` and off elsewhere; `0` turns it off |
| `harness.max_reply_continuations` | `null` | Times in a row to ask for the rest of a cut-off reply. `null` is 3 in `symphony run` and off elsewhere, where Symphony offers `continue ?` instead |
| `harness.wait_for_background` | `false` | Keep a run open until its background subagents and waking jobs finish. `symphony run` always does |
| `harness.max_parallel_tool_calls` | `3` | Tool calls that run at the same time |
| `harness.max_background_children` | `6` | Background subagents that run at the same time. Others wait their turn |
| `harness.max_restarts` | `3` | Times a run may be recovered in a row without finishing a turn |
| `harness.tool_result_max_chars` | `32000` | Characters of one tool result sent to the model |
| `harness.context_limits` | built in | Context window in tokens by model name. If a model is not known, Symphony learns the window the first time the provider refuses a request as too long. Set it for a local server that cuts long requests short without an error |
| `harness.context_warn_threshold` | `32000` | Warn when this many tokens or fewer are left |
| `harness.context_compact_ratio` | `0.8` | Compact when the conversation fills this share of the context window; `null` never compacts automatically. Set by `/autocompact` |
| `harness.compaction_keep_recent_tools` | `32` | Most recent tool results kept word for word when compacting |
| `harness.context_target_tokens` | `40000` | Most tokens of recent turns kept word for word when compacting, up to a quarter of the context in use |
| `harness.inbox_batch_items` | `16` | Waiting messages and results delivered at once |
| `harness.inbox_batch_chars` | `64000` | Characters of them delivered at once |
| `harness.subagent_system_prompt` | built in | Base prompt for subagents |
| `model_settings` | `null` | Request options for the run's model and its subagents: `temperature`, `top_p`, `max_output_tokens`, `tool_choice`, `cache_ttl` (`5m` or `1h`, Anthropic only) and `extra_body` (provider fields). Unset fields keep the provider's default |

### Skills, plugins, MCP and memory

| Key | Default | Meaning |
| --- | --- | --- |
| `skills.enabled` | `true` | Load skills |
| `skills.max_skills` | `100` | Skills loaded |
| `skills.max_context_tokens` | `6000` | Budget for the skill list in the prompt |
| `skills.roots` | `[]` | Extra skill folders |
| `skills.settings` | `{}` | Mode by skill name: `on`, `name-only` or `manual` |
| `skills.disabled` | `[]` | Skills to turn off |
| `plugins.enabled` | `true` | Load [plugins](user-guide.md#plugins) |
| `mcp.enabled` | `true` | Connect [MCP servers](user-guide.md#mcp-servers) |
| `mcp.servers` | `{}` | Servers by name |
| `mcp.max_output_chars` | `20000` | Characters of one MCP result sent to the model |
| `mcp.oauth_callback_port` | `33418` | Local port for MCP sign-in |
| `learning.enabled` | `true` | Save and use [memory](user-guide.md#learning-and-memory) |
| `learning.max_lessons` | `200` | Lessons kept |
| `learning.max_output_tokens` | `8192` | Tokens for writing memory after a run; lower values are raised to this |

### Interface and saved choices

| Key | Default | Meaning |
| --- | --- | --- |
| `theme` | `"default"` | [Theme](user-guide.md#themes) name |
| `personality` | `"direct"` | Prompt personality, set by `/personality`; `null` uses none |
| `recap_enabled` | `true` | Write a [turn recap](user-guide.md#turn-recap) |
| `title_enabled` | `true` | Name the session from the first turn; the name shows in the window title and session lists |
| `title_model` | `null` | Model for that name; `null` uses the session model |
| `notifications.sound` | `"bell"` | Attention sound: `"bell"`, `"osc9"`, or `"off"` |
| `notifications.on_turn_end` | `true` | Sound when a run finishes or fails |
| `notifications.on_approval` | `true` | Sound when a question or approval waits for you |
| `updates.enabled` | `true` | Check for a new release at startup |
| `updates.auto` | `false` | Install it without asking |
| `last_model`, `last_effort` | `null` | Your last choices, saved by Symphony |

### Accepted but unused

These keys are still accepted, and nothing reads them: `harness.max_spawn_depth`, `harness.spawn_max_turns`, `learning.context_limit`, `learning.context_max_chars`, `compaction.max_output_tokens`, `compaction.max_transcript_chars`, `plugins.entries` and `plugins.authorized_roots`.

## Environment variables

Use first-run onboarding or `/login` to add a model provider without editing a shell profile. This page is the detailed reference for provider credentials, model selection, local endpoints, and optional integrations. For a first setup, see [Quickstart](user-guide.md#your-first-coding-task).

### Credential precedence

Keys can live in `.env`. First-run onboarding and `/login` write
`~/.symphony/.env`. ChatGPT, Claude, and xAI subscription logins write
`~/.symphony/oauth/<provider>.json` (mode `0600`). Load order for keys is
process environment, then workspace `.env` if present, then
`~/.symphony/.env`. `/reload` in the TUI reloads those files, re-reads
OAuth tokens, and rebuilds the registry.

By default, an API key in the environment wins over a stored subscription token
for the same provider. Choosing **Sign in with …** in `/login` records the
subscription choice and makes it win; choosing **API key** records the reverse.
The setting is stored as `SYMPHONY_<PROVIDER>_AUTH` in `~/.symphony/.env`.

You can also select explicitly with `SYMPHONY_OPENAI_AUTH=oauth` (or `key`),
and similarly for Anthropic or Grok.

### User data paths

| Variable | Role |
| --- | --- |
| `SYMPHONY_HOME` | User-wide data and config directory used instead of `~/.symphony` (config, `.env`, OAuth tokens, sessions). The process home is not changed. |
| `SYMPHONY_NO_UPDATE_CHECK` | Set to `1` to skip the startup PyPI version check for that process. |
| `SYMPHONY_BENCH_CONFIG` | Path to the `symphony-bench` config TOML. Checked before `/opt/symphony/bench/config.toml` and the repo's `bench/config.toml`. |


### Provider credentials

| Variable | Provider |
| --- | --- |
| `OPENAI_API_KEY` | OpenAI (platform key). Alternatively sign in with ChatGPT via `/login`. |
| `ANTHROPIC_API_KEY` | Anthropic. Alternatively paste a `claude setup-token` via `/login`. |
| `GEMINI_API_KEY` or `GOOGLE_API_KEY` | Gemini |
| `XAI_API_KEY` | Grok (console API key at `api.x.ai`). Alternatively sign in with xAI via `/login` (CLI chat proxy). |
| `OPENROUTER_API_KEY` | OpenRouter |
| `AI_GATEWAY_API_KEY` or `VERCEL_AI_GATEWAY_API_KEY` | Vercel AI Gateway (OpenAI-compatible chat) |

### Subscription login

`/login` (and first-run onboarding) offers **Sign in with …** for
OpenAI, Anthropic, and Grok:

| Provider | What to do |
| --- | --- |
| OpenAI | Browser PKCE against ChatGPT. Symphony listens on `http://localhost:1455/auth/callback`. If the tab does not bounce back, paste that localhost URL. Tokens call `https://chatgpt.com/backend-api/codex`. |
| Anthropic | Preferred: run `claude setup-token` (Claude Code) and paste the token. Alternative: open the shown Claude authorize URL and paste the `code#state` from the redirect. |
| Grok | RFC 8628 device login. Open the shown URL, enter the user code, wait. Subscription traffic goes to `https://cli-chat-proxy.grok.com/v1`. An `XAI_API_KEY` still uses the console API at `https://api.x.ai/v1`. |

Gemini, OpenRouter, Vercel AI Gateway, Ollama, and local servers stay API-key /
endpoint based.

`/usage` shows account-level usage reported by configured providers, not an
estimate from local session tokens. Choose a provider with the left/right arrows;
the current model's provider is selected first. Press Ctrl+R (or R outside the
search field) to refresh, Esc to close, and use the up/down arrows to scroll.

- **ChatGPT subscription:** plan, limit windows (including extra model pools),
  reset times, credits, spend-limit status, token activity, weighted shares by
  model/speed and surface, and lifetime activity. Press 1, 2, or 3 for today,
  the past seven days, or calendar month (UTC). Model shares are relative
  provider-reported usage weights, not token counts.
- **Grok subscription:** current allowance and reset, usage by product,
  purchased credit balance, pay-as-you-go spending and cap, and the plan name.
  Team-managed accounts show the provider's usage page instead.
- **Anthropic:** subscription allowance windows. **OpenRouter and Vercel:** API
  key spend/credits, shown in dollars rather than quota percentages. Gemini,
  Ollama, local servers, and OpenAI/Grok API keys do not have a subscription
  usage report through their configured credential.

Press / to filter ChatGPT models or Grok products by name; Enter returns focus
to the scrollable report. Requests use the existing subscription login and
are asynchronous, cached in memory per credential for 60 seconds, and never
call an inference model. Some reports update daily. Missing or inaccessible
fields remain unavailable; the subscription endpoints are unofficial and may
change.

### Local providers

Ollama and generic OpenAI-compatible servers (LM Studio, vLLM, llama.cpp,
SGLang) are **opt-in**. Symphony does not probe `localhost` on startup.

| Variable | Role |
| --- | --- |
| `OLLAMA_ENABLED=1` | Register Ollama at `http://localhost:11434/v1` |
| `OLLAMA_BASE_URL` | OpenAI-compatible Ollama URL (implies opt-in) |
| `OLLAMA_HOST` | Native Ollama host, e.g. `127.0.0.1:11434` (implies opt-in) |
| `OLLAMA_API_KEY` | Optional; dummy `ollama` is used when unset |
| `LOCAL_BASE_URL` | Required to register a local OpenAI-compatible server |
| `LOCAL_API_KEY` | Optional; dummy `local` is used when unset |

`/login ollama` writes `OLLAMA_BASE_URL` (blank submit uses the default).
`/login local` asks for the base URL.

Pulled models are discovered at registry build (`/api/tags` for Ollama,
`/v1/models` for local) and registered into the runtime catalog so `/model`
can list them. They are not added to the checked-in models.dev snapshot.

### Model selection

| Variable | Role |
| --- | --- |
| `SYMPHONY_MODEL` | Highest-priority `provider:model` override |
| `OPENAI_MODEL` | OpenAI default when that provider is registered |
| `ANTHROPIC_MODEL` | Anthropic default |
| `GEMINI_MODEL` | Gemini default |
| `GROK_MODEL` or `XAI_MODEL` | Grok default |
| `OPENROUTER_MODEL` | OpenRouter default (`provider/model` slug, e.g. `openai/gpt-4o`) |
| `VERCEL_MODEL` or `AI_GATEWAY_MODEL` | Vercel AI Gateway default (`provider/model` slug) |
| `OLLAMA_MODEL` | Ollama default when that provider is registered |
| `LOCAL_MODEL` | Local default when that provider is registered |

### Base URLs

| Variable | Role |
| --- | --- |
| `OPENAI_BASE_URL` | Compatible OpenAI-style endpoints |
| `ANTHROPIC_BASE_URL` | Anthropic-compatible endpoints |
| `GEMINI_BASE_URL` | Gemini-compatible endpoints |
| `XAI_BASE_URL` | xAI-compatible endpoints |
| `OPENROUTER_BASE_URL` | OpenRouter OpenAI-compatible endpoint |
| `AI_GATEWAY_BASE_URL` | Vercel AI Gateway OpenAI-compatible endpoint |
| `OLLAMA_BASE_URL` | Ollama OpenAI-compatible endpoint |
| `LOCAL_BASE_URL` | Local OpenAI-compatible endpoint |

### Web search (optional)

| Variable | Role |
| --- | --- |
| `EXA_API_KEY` | Sent to Exa by the `web_search` tool. Unset, the tool uses Exa's free, rate-limited keyless access. Set, searches use (and are billed to) that Exa account. |

### Browser verification

| Variable | Role |
| --- | --- |
| `SYMPHONY_BROWSER_EXECUTABLE` | Optional path to a trusted, installed Chromium executable; otherwise Playwright installs its pinned headless shell on demand. |
| `PLAYWRIGHT_BROWSERS_PATH` | Optional Playwright browser-cache directory. |

The browser runs with Chromium's sandbox enabled. On Linux, required system libraries and browser sandbox support must already be installed. This plugin never installs system libraries with elevated privileges.

### Catalog generation (maintainers)

These only affect `core_ai/scripts/generate_models.py` and the opt-in build
refresh. A normal install or build never reads them and never contacts
models.dev.

| Variable | Role |
| --- | --- |
| `CORE_AI_GENERATE_STRICT` | `1`: the script fails instead of keeping the old snapshot when models.dev is unreachable |
| `CORE_AI_MODELS_DEV` | `0`: the script skips the network and rewrites from the existing snapshot |
| `MODELS_DEV_URL` | Mirror or test endpoint instead of `https://models.dev/api.json` |
| `CORE_AI_REFRESH_CATALOG` | `1` at build time: the Hatch hook refreshes the catalog (strict). Unset by default |

## stdio protocol

`symphony stdio` is the versioned JSONL boundary for desktop and other external
hosts. The coding agent owns execution and persisted checkpoints. A host sends
one `run` per prompt. The protocol decides what that means.

The `ready` frame carries `session_id`, `model`, `workspace`, `branch`,
`client`, `protocol_version` (currently `4`) and `capabilities`. Protocol 2
advertised `runs`, `resume`, `interrupt`, `input`, `steer`, `models`, `images`,
`subagents`, and `commands`; protocol 3 adds `sessions`, `model_switch` and
`widget_fields`; protocol 4 adds `artifacts`. A host sends `run`, `answer`, `interrupt`, or `steer`
commands, or a request with a `request_id` (below), and reads `event`,
`input_requested`, `error`, `done`, and reply frames. `answer` and
`interrupt` are passed to `CoreHarness.submit` as `Answer` and `Interrupt`
operations, and `steer` goes to `CoreHarness.send`. `{"type":"steer","prompt":"..."}` adds a user message
to the active run before its next model call and is an error when no run is
active. A `run` that arrives while `harness.run` is active is the same
injection: the text is queued and `message_injected` reports it. A steer
that the run ends without reading stays in the session inbox and joins the next `run`. Hosts do not
detect that themselves. A slash command, an image attachment, or a `run` whose
task is not inside the harness is still rejected with `a run is already active`.

A question arrives as the ordinary `question_asked` event, the same as in
every other host, followed by the protocol 2 `input_requested` frame with the
same `request_id`. Reply to either with one `answer` command.
Unknown control-plane events can be ignored without losing the terminal
`done` frame. A later version must change the version number when it changes
required frame semantics.

After `ready`, send `{"type":"model/list","request_id":"catalog-1"}` on stdin.
Symphony responds with a `models` frame carrying the same `request_id`. Each
row has a qualified
`id` (`provider:model`), display `label`, `provider`, `description`,
`context_limit` (tokens, or null), and `reasoning_levels`. The default ID is
also returned as `default`; hosts should keep the qualified ID when selecting
a model. The provider is the API route, so gateway models identify the gateway
even when its upstream model has another vendor.

### Requests

Each request carries a `request_id` and gets exactly one reply frame with the
same `request_id`, or an `error` frame with it.

| Request | Reply | Capability |
| --- | --- | --- |
| `{"type":"model/list"}` | `models`: `models` rows and `default` | `models` |
| `{"type":"command/list"}` | `commands`: the slash-command catalog | `commands` |
| `{"type":"session/list"}` | `sessions`: this client's parent sessions, newest first, each with `session_id`, `handle` (what `read_thread` takes after `#`), `updated_at`, `message_count`, `first_message`, `client`, `active` | `sessions` |
| `{"type":"session/history","session_id":"..."}` | `session_history`: `session_id`, `messages` (the transcript; assistant `tool_calls` are `{id, type: "function", function: {name, arguments}}` with `arguments` a JSON string), `events` (`[event, payload]` journal pairs) and `children` | `sessions` |
| `{"type":"model","model":"provider:model"}` | `model_selected`: `model`, `context_limit`; an error during an active run | `model_switch` |
| `{"type":"artifacts_list","session_id":"..."}` | `artifacts`: `session_id`, `artifacts` (manifests in creation order); `session_id` defaults to this worker's session | `artifacts` |
| `{"type":"artifacts_get","session_id":"...","artifact_id":"..."}` | `artifact`: `session_id`, `artifact` (the manifest), `path` (absolute path of the entry file), `files` (the latest version's files, relative to its folder) | `artifacts` |

#### Fork a session

With the `session_fork` capability, send `session/checkpoints` to list eligible
branch points or `session/fork` to copy the conversation from its start through
one completed checkpoint. Both requests take a `request_id` and an optional
`session_id` (defaults to the worker's current session). Checkpoint discovery
returns a `session_checkpoints` reply with `checkpoints`, ordered oldest first;
each row has a one-based `checkpoint_id` and a transcript `message_count`.

```json
{"type":"session/fork","request_id":"f1","session_id":"source","checkpoint_id":2}
```

Omit `checkpoint_id` to use the latest completed checkpoint. After publishing the
new session, the agent replies:

```json
{"type":"event","event":"session_created","request_id":"f1","payload":{"session_id":"new-id","source_session_id":"source","checkpoint_id":2}}
```

The client can open a worker with `--session-id` set to the returned ID. The
original worker stays on its session, even if it is still working. The fork
preserves messages, archived images, and compacted model context, but does not
copy active tasks, approvals, artifacts, or workspace files.

### Subagents

Subagents use the ordinary `event` envelope: the parent emits
`agent_spawned` with `child_id` and `tool_call_id`; child events carry that
`child_id` as `agent_id`; the parent emits `agent_completed` or `agent_failed`
with `child_id` when it settles. Hosts can route child traffic into a nested
view using the spawning tool call ID.

### Protocol 3: widget fields

`ready` reports `"protocol_version": 3` and the `widget_fields` capability. Every
protocol 2 key is unchanged; hosts that ignore unknown keys keep working.
The stdio server and the TUI add these fields through one shared
`coding_agent.runtime.event_fields.EventFields`. `parent_call_id` is the
`tool_call_id` of the `spawn_agent` call that started the emitting subagent,
and `null` for top-level events.

| Event | Added fields |
| --- | --- |
| `tool_execution_started` | `call_id`, `parent_call_id` (`started_at` was already present) |
| `tool_execution_output` | `call_id`, `stream` (`"stdout"` or `"stderr"`), `parent_call_id` (from the call's `tool_execution_started`) |
| `tool_execution_completed` | `call_id`, `exit_code`, `summary`, `search_results`, `parent_call_id` (`status`, `result` and `duration_ms` were already present) |
| `question_asked` (approval) | `target`, `detail`, `bytes` (`tool_call_id`, `choices`, `default` were already present) |
| `question_asked` (`ask_user`) | `tool_call_id`: the asking call |
| `input_requested` (approval) | top-level `target`, `detail`, `bytes` (also kept in `metadata`) |
| `agent_spawned` | `parent_call_id` (same value as `tool_call_id`) |
| `subagent_step` (new, derived) | `session_id` (the parent session), `agent_id`, `parent_id`, `parent_call_id`, `turn`, `started_at`; follows each subagent `turn_started` |

- `exit_code` is the bash process's exit status; it is `null` for other tools,
  background jobs, and timeouts. A non-zero exit is `status: "error"` and the
  result starts with `exit=N`, but consumers should read `exit_code`.
- `summary` is `{lines, matches, added, removed, start_line}`, each an
  integer or `null`: `lines` for bash and read_file, `matches` for search,
  `lines` and `added` for write_file, `added`, `removed` and `start_line` for
  patch, and `start_line` for read_file too. Failed non-bash calls report all
  `null`.
- `start_line` is recorded per call by the tool, never parsed from `result`.
  For patch it is the 1-based line, in the file as it was before the edit,
  where `old_str` first matched. For read_file it is the number of the first
  line of a text read (its `offset`); each result line is that number plus its
  index, right-aligned to one width, then `|`. It is `null` for image reads
  and reads that returned no lines.
- `search_results` (search only, else `null`) lists the search tool's results
  in order: `{path, line, text}`, where `line` is `null` and `text` is empty
  in files mode. `summary.matches` is its length.
- Answer a question or an approval with the `answer` command:
  `{"type":"answer","request_id":"...","value":"<one of choices>"}`.
- `bytes` is the UTF-8 size of a write_file `content` or patch `new_str`, else `null`.
- The session journal stores the same fields: `build_agent` gives the
  JSONL store its own `EventFields`, approval questions are emitted through
  the harness so they are journaled, and `subagent_step` is journaled in the
  parent session. `session/history` events and resumed sessions therefore
  carry `call_id`, `parent_call_id`, `duration_ms`, `exit_code`, `summary`,
  `search_results`,
  the approval `target`/`detail`/`bytes`, and `subagent_step`.
- `tool_execution_output` chunks are live only. Bash emits them on the sink,
  outside `CoreHarness.emit`, so they are not stamped or journaled; the
  completed event's `result` is the stored output. Journaling `stream` per
  chunk needs a core change: route chunks through `CoreHarness.emit` (or hand
  tools a stamped emit).
- Sessions recorded before protocol 3 lack these fields. Clients render those
  calls without the facts; they do not derive them from `result` text.

### Protocol 4: artifacts

The `artifacts` capability lists explicit presentations. Pass `kind`, `path` and an optional `title` to `create_artifact`. The path must name an existing file under `.symphony/artifacts/<name>/` in the workspace. Content arguments and separate update and delete tools have been retired.

The session index stores metadata only. The manifest includes a stable ID, kind, title, workspace-relative source, entry filename, MIME type, size, SHA-256 of the entry at presentation time, timestamps and presentation count (`version`). Repeating a path refreshes its preview. Earlier counts do not identify archived files. Older session snapshots remain readable.

The harness emits `artifact_created` on first presentation and `artifact_updated` on subsequent presentations, carrying the manifest and absolute entry path.

## Agent Client Protocol host

`symphony acp [--model PROVIDER:MODEL] [--unattended]` speaks the
[Agent Client Protocol](https://agentclientprotocol.com) (version 1) as
JSON-RPC 2.0 over stdio, one message per line. Editors and other ACP clients
start it as a child process. Standard output carries protocol messages only;
diagnostics go to standard error.

The host is a translator. It owns no agent logic: the same event stream and
the same `CoreHarness.submit` operations drive the TUI and the JSONL host.

### What is implemented

| ACP | Symphony |
| --- | --- |
| `initialize` | Returns protocol version 1, `agentInfo`, and capabilities. |
| `session/new` (`cwd`) | Builds a coding agent for that workspace. The reply's `sessionId` is the Symphony session id. One process can hold several sessions. |
| `session/prompt` | Runs one turn on the prompt's text. The reply carries `stopReason`: `end_turn`, `cancelled`, `max_turn_requests`, `max_tokens` (also a cost limit or a truncated reply), or `refusal` (a refusal or a content filter). |
| `session/cancel` | `Interrupt("user_cancel")`. |
| `session/update` | Sent for `text_delta` (`agent_message_chunk`), `reasoning_delta` (`agent_thought_chunk`), tool events (`tool_call`, `tool_call_update`), `context` (`usage_update`), and injected user input (`user_message_chunk`). |
| `session/request_permission` | Sent for a `question_asked` event that has choices, such as an approval. The selected option is returned to the run as an `Answer`. |
| `_symphony/steer` (`sessionId`, `prompt`) | Extension. `CoreHarness.send`: adds a user message before the run's next model call. If the run ends first, the message joins the next prompt's run. Replies `{"accepted": bool}`; `false` means no run is active. Advertised under `agentCapabilities._meta.symphony.steer`. |

### Limits

- `session/load` is not implemented (`loadSession` is `false`). Start a new
  session instead.
- Prompts are flattened to text. `text`, `resource_link`, and text
  `resource` blocks are read; images and audio are not.
- `mcpServers` in `session/new` is ignored. Servers from `mcp.servers` in `config.json` are available through the `mcp` tool.
- Only the root agent is narrated. A subagent appears as the parent's
  `spawn_agent` tool call.
- A question without choices (a free-text `ask_user`) cannot be expressed as
  a permission request, so it takes its default answer.
- A cancelled or malformed permission outcome denies an approval.
- Config options and slash commands are not exposed.

### Plugin events

Any enabled plugin with a Python addon can call `await api.emit("browser.click", {"action": "click", "status": "started"})`. The loader binds the plugin name to its addon directory. The sink receives `plugin_event` with `plugin`, `topic` and `data`. Optional `run_id` and `tool_call_id` fields also appear at the envelope level. A topic cannot dispatch a harness lifecycle event. Standalone addons outside plugins retain subscription access and receive a permission error if they try to publish.

The build-verify plugin sends `browser.<action>` with started, completed, failed or cancelled status. Web displays the latest action, passed assertions, diagnostic count and the latest explicit screenshot when its base64 JPEG fits 350,000 characters. Screenshots can contain sensitive page content. Use disposable test data. Live status resets on a new run. Publish screenshots as artifacts for durable evidence.

Any enabled plugin addon can include a `widget` in any event. For example, `await api.emit("tests.progress", {"widget": {"title": "Tests", "message": "Running", "busy": True, "detail": "12 of 20"}})`. Web keeps one widget per plugin until the next run. Each update replaces its text. Optional top-level `jpeg` holds a base64 preview and `widget.clear_image` removes a stale preview. The terminal uses `busy` for working text, `warning` for warnings and `notify` for transcript notices. Events without a widget do not change either UI.
