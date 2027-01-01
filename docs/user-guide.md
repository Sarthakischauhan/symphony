# User guide

## Install Symphony

Python 3.11 or newer is required. The Python packages are published on PyPI:

| PyPI package | Import | What it is |
| --- | --- | --- |
| `symphony-core` | `core_ai` | Model providers and streaming types |
| `symphony-harness` | `core_harness` | Agent loop, tools, limits, and events |
| `symphony-code` | `coding_agent` | Coding agent and `symphony` terminal command |

The server distribution is named `symphony-server` (import `core_server`, command `core-server`).

### Install a published package

```sh
python -m pip install symphony-code
symphony --workspace /path/to/project
```

`symphony-code` depends on `symphony-core` and `symphony-harness`, so that one install includes them. Install a library on its own when you do not want the coding agent:

```sh
python -m pip install symphony-core
python -m pip install symphony-harness
```

`symphony`, `symphony-code`, and `coding-agent-tui` launch the same terminal application.

### Install with uv

Install [uv](https://docs.astral.sh/uv/) first. To put the coding agent on your PATH:

```sh
uv tool install symphony-code
symphony --workspace /path/to/project
```

Drawing Mermaid diagrams in the TUI needs the optional `diagrams` extra: `uv tool install 'symphony-code[diagrams]'`. Without it, a ` ```mermaid ` block shows as a plain code block. The installer can add the extra too: `curl -fsSL https://raw.githubusercontent.com/Sarthakischauhan/symphony/main/install.sh | sh -s -- --diagrams`, or set `SYMPHONY_DIAGRAMS=1`. Re-running the installer keeps the extra if it is already installed (`uv tool list --show-extras`).

Upgrade later with `uv tool upgrade symphony-code`. Run it once without installing the tool with `uvx symphony-code --workspace /path/to/project`.

To depend on a package from a project:

```sh
uv add symphony-code
uv add symphony-core
uv add symphony-harness
```

`uv add symphony-code` pulls in `symphony-core` and `symphony-harness`. Use the two library commands only when the project does not need the coding agent.

You also need credentials for a supported model provider. The first launch can guide that setup. See the [quickstart](#your-first-coding-task) and the [environment reference](reference.md#environment-variables).

**Safety:** workspace tools and shell commands run with your user permissions. Approval prompts are not a sandbox. Read [SECURITY.md](../SECURITY.md) before using Symphony with an untrusted workspace or unattended.

### Work from source

Contributors and anyone running `main` from source clone the workspace:

```sh
git clone https://github.com/Sarthakischauhan/symphony.git
cd symphony
uv sync
uv run --package symphony-code symphony --workspace /path/to/project
```

The current directory is the default workspace. Check the checkout with `uv run pytest`. The published packages match their corresponding releases; `main` can contain newer changes that are not on PyPI yet.

For video sampling with the checkout's `read_file`, install FFmpeg separately and put both `ffmpeg` and `ffprobe` on PATH. They are optional for text and images.

## Your first coding task

This walkthrough takes you to a change you can inspect on disk. If Symphony is not installed yet, follow [Install Symphony](#install-symphony) first. A source checkout is optional.

### 1. Start in the project you want to edit

Launch the installed command with your target workspace:

```sh
symphony --workspace /path/to/project
```

If running from a source checkout instead, replace `symphony` with `uv run --package symphony-code symphony` in the commands below, from the Symphony repository root.

On first launch, add a provider when prompted, or set an API key before starting. For example:

```sh
export OPENAI_API_KEY=sk-...
symphony --workspace /path/to/project
```

Keys entered during onboarding are stored under `~/.symphony`; see [provider configuration](#configure-symphony-code) before changing how credentials are stored.

### 2. Ask for a checkable change

Try a small task with an obvious result:

```text
Create hello.py with a greet() function and a test, then run the test.
```

Read the proposed actions. Symphony may ask before running shell commands or overwriting files. Inspect the resulting diff and test output yourself; a model's completion message is not proof that a task is correct.

### 3. Use the controls

- Type `/` to discover slash commands; `/model` selects a model.
- Type `@` at the end of a workspace-path mention to get file suggestions.
- Type `#` to [link another thread](#link-another-thread).
- Press `Ctrl+T` to choose how much effort the model spends.
- Press `Esc` or `Ctrl+X` to cancel an active run.
- Press `Ctrl+B` to open the agent dashboard; `Ctrl+G` opens subagent sessions.

The [TUI guide](#use-the-terminal-interface) explains the transcript and keyboard controls. The [tool guide](#workspace-tools) describes what the agent can do in your workspace.

### 4. Continue later

Start the session picker with:

```sh
symphony --resume
```

Session storage and recovery options are explained in [Sessions](#sessions).

## Use the terminal interface

Symphony Code presents your task, model response, tool activity, and approval requests in one terminal conversation. Launch the installed `symphony` command from your project, or use `--workspace PATH` to choose it. See [Quickstart](#your-first-coding-task) for the first run and the [source instructions](#work-from-source) if running from a checkout.

### The start screen

Before the first message, a card at the top shows whether the workspace has an `AGENTS.md`, how many skills and plugins loaded, and the active personality. Beside or below it are your five most recent conversations. Click one to reopen it in place. A tip under the card changes every few seconds. A `art = [...]` list in `.symphony/dashboard.toml` replaces the logo. The card drops recent rows and padding to fit short terminals.

### The conversation

Type a request in the composer and press Enter. While a run is active, the transcript shows model output and tool activity. Approval or question prompts appear when interaction is needed. Review the changes in your project. The transcript records activity, but it does not replace checking the result.

### Tool activity

Tool calls show up the way Grok Build's scrollback shows them:

- **Reading and searching fold.** A run of reads and searches becomes one row that counts what happened, such as `Read 3 files, Searched 2 patterns`. The verbs are present tense while a call is still running. Click the row, or press Enter on it, to list the calls; click a finished call to open its details.
- **Every other call keeps its own row**, such as `Update app.py +9 -0` or `Bash uv run pytest`. A running command shows its last output lines under the row. Click a finished row, or press Enter, to open its diff or output in place. Double-click it, or press `o`, to open the details drawer on the right: switch views with `1`–`9` or Tab (an edit has Diff, Split and Arguments; a command has Output, Command and Arguments), with search, wrap, and copy. Code in the drawer is highlighted in the theme's colors, and a read is numbered from the line it started at.
- **Long runs trim themselves.** Past 10 rows in a row, the older ones fold behind a row that counts them, such as `Edited 8 files, Ran 3 commands`. Click it to show them again.

Reads and edits count distinct files, so six edits to one file read `Edited 1 file`. When the run finishes, its work folds into a single summary above the final reply; subagents, generated images, and background jobs stay where they are.

### Controls

| Action | Control |
| --- | --- |
| Open the slash-command menu | Type `/` |
| Get workspace-path suggestions | Type `@` at the end of a path mention |
| Link another thread | Type `#`, then part of its title |
| Queue a message during a run | `Enter` |
| Send a message into the active run | `Ctrl+Enter`, or `Enter` on an empty composer for the oldest queued message |
| Edit the last waiting message | `↑` on an empty composer |
| Cancel an active run | `Esc` or `Ctrl+X` |
| Open subagent sessions | `Ctrl+G` |
| Open the agent dashboard | `Ctrl+B` |
| Choose the model's effort | `Ctrl+T`, `/effort`, or click the level beside the model name |
| Choose when context compacts | `/autocompact`, or click the context usage in the footer |

You can ask for a plan as an ordinary conversation request, but there is no separate planning mode or plan-approval gate. Such a request does not restrict tools or replace normal tool approvals. Commands and shell side effects still require careful review. See the [security policy](../SECURITY.md).

### Queue and steer

You can keep typing while the agent works. Each message goes one of two ways:

- **Queue it** with `Enter`. It waits above the composer and starts its own run when the current one ends. Queued messages run in order, one at a time.
- **Steer** with `Ctrl+Enter`. The message joins the active run before its next model call, so a tool that is already running finishes first. The row reads `Steering: …` until the model has it, then the message appears in the transcript.

Terminals that do not report `Ctrl+Enter` treat it as `Enter`. There, press `Enter` twice: once to queue the message, and once more on the empty composer to send the oldest queued message into the run.

`↑` on an empty composer takes back the waiting message you sent last, steering or queued, with its pasted text and images. Clear the composer to discard it, or press `↑` again on the empty composer for the one before.

Both kinds of message are saved with the session in the same inbox that delivers background results, so they survive a restart and stay with their conversation. If a run is cancelled, fails, or reaches a limit, everything still waiting is kept and paused. Press `Enter` on the empty composer to continue: a steering message goes first, then the queue. If you send a new message instead, the waiting steering message joins that run.

### Effort

The top bar shows the active effort beside the model name, such as `gpt-6.2-sol · high`. Models without effort settings show no level, and the label is hidden in terminals narrower than about 60 columns.

`Ctrl+T` opens a slider with the levels the active model supports. Move with `←`/`→`, a number key, or a click. `d` selects the model's own default, Enter applies, and Esc cancels. `/effort high` sets a level directly.

You can change effort during a run; it applies from the next model call. Symphony saves the level with the session and starts new sessions with the last one you chose. Switching to a model that lacks the level resets it to the default. Changing effort mid-conversation can make the provider rebuild its prompt cache.

### Background work

A background subagent or a background `bash` job keeps running after the agent
answers. When one finishes, its result reaches the agent in one of two ways:

- **It continues the session.** A background subagent's result, and a `bash`
  job the agent started with `on_close: "wake"`, start a new run when the
  session is idle. A notice reads `Background work finished · continuing`, and
  the run streams in the transcript like any other. Several results that are
  already waiting arrive together in one run. An
  [event you watch](#watch-events-from-a-server) continues the session the same way.
- **It waits for your next message.** A `bash` job started without
  `on_close: "wake"` (the default), or a job you or the agent stopped, shows a
  notice such as `Background job 3f2a1c9b7d10 exited 0 · delivered with the next turn`.
  The agent sees the result when you next send a message.

If a run is already going, the result joins it at the next model turn instead.
An automatic run uses the same approval rules and limits as one you start.
After five automatic runs in a row, or after a run that was cancelled, failed
or hit a limit, Symphony stops continuing on its own and shows how many results
are waiting; your next message delivers them. Set `harness.inbox_wake_budget`
in the [settings file](#settings-file) to change the five, or to `0` to never
continue automatically.

Results wait only while Symphony is open; nothing watches for them after you
close it, and closing stops your background jobs and subagents. A result that
arrived but was not delivered is kept, and when you reopen the conversation a
notice says how many are waiting. They are delivered with your next message,
not run automatically.

### Turn recap

After a successful interactive response, Symphony generates a short recap of the
outcome and any remaining work in the background. It appears below the answer,
is saved with the session, and is never added to the model's conversation history.
The recap uses the current provider and model in a separate, bounded, tool-free
request. It consumes provider usage but does not block the composer. A queued
follow-up, new prompt or session switch takes priority over an unfinished recap.
Failed, cancelled, and empty turns do not generate one. Recaps are independent
of learning and are not generated by unattended or non-interactive runs.

Set `"recap_enabled": false` in `~/.symphony/config.json` and reload or restart to disable them.

### Continue a conversation

Use `/new` to start a fresh session. Click a recent conversation on the start screen to reopen it, or launch with `--resume` to choose any saved session. A conversation open in another Symphony window cannot be reopened until that window moves on. Session storage and recovery behavior are documented in [Sessions](#sessions).

### Commands and configuration

Type `/` to discover commands, or consult the [slash-command reference](reference.md#slash-commands). Change colors with `/theme` ([themes](#themes)). Change provider credentials and approval defaults in [Configuration](#configure-symphony-code).

## Configure Symphony Code

### Agent profiles

Select a named profile with `symphony --profile reviewer` or `symphony run --unattended --profile reviewer "Review the changes"`. Profiles live at `.symphony/agents/NAME.yaml` (or `.yml`) in the workspace, or under `~/.symphony/agents/`; a project profile takes precedence. `SYMPHONY_HOME` overrides the user directory. Names contain only letters, numbers, `_`, and `-`.

```yaml
name: reviewer
model: anthropic:claude-sonnet-4-6
instructions: |
  Review changes for correctness and missing tests.
tools:
  - read_file
  - search
```

To give a profile everything a plugin brings, name the plugin instead of each tool. This one can only talk to you and use the [coding tools](#coding-tools), Code Mode included:

```yaml
name: builder
tools: [ask_user]
plugins: [coding-tools]
```

To use a profile for a delegated task, ask the main agent to use that profile when spawning a child. Child profiles may only select tools already available to the parent, and cannot change approval rules. The parent can select a model from the configured providers' model catalog; an explicit choice overrides the profile model, and otherwise the child inherits the parent model. Catalog entries do not guarantee availability on your account. While a child is running, `Ctrl+G` opens its transcript, where you can send guidance from the same composer as the main conversation. A finished child takes no more messages from you: press `f` on its screen to fork its conversation into a new one, which opens the way `/fork` does. The parent can use `message_agent` to message a child, continue a stopped one, or list its children with an empty child ID. After a restart, children of the conversation come back when you send the next message; one that was still working is marked `interrupted` until the agent continues it.

All fields are optional; if supplied, `name` must match the filename. `model` is a default, overridden by `--model`. `instructions` supplement the base prompt. `tools` is an exact allowlist of registered tools, including addon tools, `spawn_agent`, and `message_agent`; omit it to keep the normal tool set. `plugins` lists the plugins whose tools the profile gets, on top of `tools`; omit it to leave plugins to the `tools` rule, or set it to `[]` for a profile without any plugin's tools. A plugin that is off or not installed, an unknown tool and an unknown field are errors. An allowlist is not a sandbox: tools such as `bash` can perform arbitrary actions with your permissions. Profiles do not change approvals or child-agent security policy. Profiles are selected explicitly and are not saved with a session; select the same profile when resuming. `--resume --continue` does not accept a profile.


Set up a model provider, choose defaults, and decide how the coding agent asks before acting. For workspace setup, start with the [quickstart](#your-first-coding-task); the complete environment-variable list is in the [environment reference](reference.md#environment-variables).

### Providers and models

On first launch, Symphony can help configure a provider. In the TUI, use `/login` to add or change credentials and `/model` to choose a model. API keys can also be set in the process environment or `.env` files. Do not commit credentials. Provider priority, subscription login, local providers, and model overrides are documented in the [environment reference](reference.md#environment-variables).

The TUI refreshes model metadata from the public [models.dev catalog](https://models.dev/) in a background subprocess at startup for configured OpenAI, Anthropic, Gemini and Grok providers. Fetching and parsing do not run on the UI event loop. No provider credentials are sent to models.dev. If the refresh fails, the bundled catalog remains available. A listing does not guarantee that your API key, subscription, endpoint or account has access to that model; the provider determines access and may reject a request.

### Settings file

Coding-agent settings are stored in the user-wide `~/.symphony/config.json` file, or in the directory selected by `SYMPHONY_HOME`. The same settings apply across projects; workspace paths do not select a separate config file. First launch creates the file with defaults. You can edit it directly, but keep valid JSON. The [settings reference](reference.md#settings) lists every key.

Configuration is loaded and maintained as a complete settings file. The TUI creates `~/.symphony/config.json` with defaults on first launch; edit that file to customize settings. For example, to require a prompt before bash commands:

```json
{
  "approvals": {
    "mode": "ask",
    "require_for_bash": true
  }
}
```

Known settings are validated. Unrecognized settings are ignored when the file is loaded and removed the next time Symphony refreshes it, including settings added by a newer version. Keep a backup if you switch between versions and want to preserve those settings.

### Updates

Before the TUI starts, an installed `symphony-code` release is compared with the latest release on PyPI. Only a uv tool install of the PyPI release (what `install.sh` or `uv tool install symphony-code` sets up, as `uv tool list` reports it) is ever upgraded, with `uv tool install --upgrade`. A run from a source checkout, a local `file://` install (editable or not), a git install, and a pip install are never replaced; upgrade a pip install with pip yourself. When the versions differ, Symphony opens a screen with **Update now** and **Not now**. Set `updates.auto` to install the newer release without that screen:

```json
{
  "updates": {
    "enabled": true,
    "auto": false
  }
}
```

`updates.enabled: false` skips the check. `SYMPHONY_NO_UPDATE_CHECK=1` skips it for one process. An unattended command updates only when `auto` is already true; otherwise it keeps the installed version instead of prompting. Run `symphony update` to update explicitly without reading the config. After a successful update, Symphony runs `symphony doctor --check --offline` in a fresh process; restart `symphony` afterward. The install script runs the same read-only check after installation. These checks report problems without applying repairs. Direct pip and uv installations do not run the check automatically. A failed download or install leaves the current version running.

Older Symphony releases can reject settings written by a newer release, including `theme`. If that older release does not support `symphony update`, upgrade it directly with `uv tool install --upgrade symphony-code`. This preserves the config file. Removing an unrecognized setting is also possible, but loses that setting.

### Tool approvals

By default, approval prompts are required for `bash` commands outside a small read-only list, overwriting an existing file, broad patches, changes to git's own configuration (`.git/`, `.gitconfig`), web searches, MCP tool calls, and opening a local browser origin. The coding-agent approval add-on implements these prompts. The generic harness does not. Rules are checked in the order deny, ask, allow. `approvals.deny` applies in every mode and to subagents. `approvals.ask` and `approvals.allow` apply in ask mode. Subagents never prompt: whatever is not denied runs, including calls that an `ask` rule matches. `Allow for session` skips later prompts for exactly the same bash command, file, MCP tool or browser origin, and for all web searches. `Always allow` changes the active agent session. It is not always a persistent config edit.

Patterns match the bash command or the file path. A web search is matched as `web_search:<query>` and an MCP call as `mcp:<server>/<tool>`, so a bash rule such as `git *` never applies to either. For example, `"allow": ["web_search:*"]` stops the search prompt and `"deny": ["web_search:*"]` blocks every search. Setting `approvals.require_for_web_search` to `false` also stops the prompt. The browser matches `browser:<action>` and, for calls with a URL, `browser:<action>:<url>`. `approvals.require_for_browser: false` skips the open prompt; `"deny": ["browser:*"]` blocks browser calls. The browser is not available to subagents.

A rule is a glob, or a regular expression after `re:`. Prefix it with a tool name to limit it to that tool: `bash:re:^npm run (build|lint)$`, `write_file:*.md`, `spawn_agent:*`. Tools without a command, path or query, such as `search` and `spawn_agent`, accept only `*`. Write `addon:<tool>:*` for a tool that an addon provides. An invalid regular expression or an unknown tool name is a configuration error, so a rule cannot be silently ignored. `approvals.rules` takes the same rules as objects with `tool`, `match`, `regex`, `exact`, `action` and a `reason` shown in the prompt.

Bash commands are parsed before rules apply:

- **Allow** needs every command on the line to be allowed. A line with expansions, substitutions, subshells, comments, line continuations or redirects to a file always asks, even if a pattern matches it. Redirects to `/dev/null` and `2>&1` are fine. Two patterns cover a whole line as it is: `bash:*`, and a line written out in full without wildcards. Regular expressions see the command after quotes are removed.
- **Deny** and **ask** match the line as typed and each command in it, including commands in substitutions, subshells and `bash -c`, and behind `env`, `sudo`, `xargs` and similar wrappers. A command that a program builds at run time can still get past them.

Without a rule, ask mode runs these without a prompt: read-only `git` subcommands, `rg`, `grep`, `head`, `tail`, `wc`, `which`, `type`, `pwd`, `whoami`, `uname`, `date`, and `ruff check`. Flags are checked against a list, and an unlisted flag asks. Set `approvals.use_default_rules` to `false` to be asked for these too. Test runners (`pytest`, `npm test`, `cargo test`, `go test`, `mypy`, `pyright`, and `uv run` with `pytest`, `mypy`, `pyright` or `ruff check`) run code from the project, which the agent can write, so they ask. Set `approvals.allow_test_runners` to `true` to run them without a prompt.

**Approvals are not a sandbox.** Bash and workspace tools execute with the current user's permissions; absolute paths are available. A bare `CoreHarness` has no approval policy. Review [Security](../SECURITY.md) before changing defaults or running unattended.

### Unattended runs

The headless `symphony run` command requires `--unattended` to acknowledge automatic approvals. Deny rules still apply, but they are not a containment mechanism. Use a disposable environment for tasks you cannot trust. See the [CLI reference](reference.md#symphony-run-headless-coding-run).

### Theme

`theme` in `config.json` is `"default"` or the name of a plugin theme such as `"dracula:Dracula"`. Set it with `/theme` or `symphony themes use`; see [themes](#themes).

### Skills and plugins

Skills are prompt files the model reads when they match the task; plugins package skills and addon code. Install and manage both from the shell or from the TUI with `symphony skills ...` / `/skills ...` and `symphony plugins ...` / `/plugins ...`; see the [plugin guide](#plugins), the [CLI reference](reference.md#command-line-reference), and the [developer guide](developer-guide.md#skills-and-plugins). Plugin state (installed, enabled) is kept in `plugins/state.json` under the Symphony home, not in `config.json`.

Type `/<skill>` to force one skill for the next turn, or `/<plugin>:<skill>` for a plugin skill. `/create-profile a reviewer` reads the bundled profile skill and then the request. Several skills can lead one message, up to six. A skill name after other text is not invoked. `/skills` still manages installation. Disabled skills cannot be invoked; a `manual` skill is hidden from the model until you invoke it.

The `skills` and `plugins` sections of `config.json`:

```json
{
  "skills": {
    "enabled": true,
    "max_skills": 100,
    "max_context_tokens": 6000,
    "roots": [],
    "settings": {"orient": "name-only", "deploy": "manual"},
    "disabled": ["noisy-skill"]
  },
  "plugins": {"enabled": true}
}
```

- `max_context_tokens` (default 6000) bounds the skill catalog in the system prompt. Over budget, the longest descriptions are dropped first, then the last names; `/skills` shows each skill's token cost and what was trimmed.
- `settings` maps a skill name to `on` (name, description and path), `name-only`, or `manual` (not listed until you invoke it with `/<skill>`). `symphony skills mode` edits it.
- `disabled` skills are not loaded. `symphony skills disable` edits it.
- `plugins.enabled: false` turns every plugin off.

`plugins.entries` and `plugins.authorized_roots` are still accepted so a config written by 0.0.5 loads, but nothing reads them. `plugins.enabled` is the switch. Install plugins with `symphony plugins add`; enabled state is kept in `plugins/state.json`. Plugin addon code runs with your permissions while the plugin is enabled. Disable it with `symphony plugins disable <name>`.

### Context

When a conversation fills most of the model's context window, Symphony asks the model to summarize it and replaces the older turns with that summary. Your first message, your recent messages and the latest turns stay word for word. The full conversation stays in the session's `messages.jsonl`, and the agent knows where that is, so it can look up a detail the summary left out.

`/autocompact` opens a slider for how full the context gets first, from 20% to 90%, or off. The default is 80%. Move with `←`/`→`, a number key, or a click; `d` selects the default, Enter applies, and Esc cancels. `/autocompact 50` sets it directly, from 10 to 95. The change applies from the next model call and to later sessions. A lower threshold sends less with every request, which costs less and suits models with very large windows; a higher one keeps more detail in view.

Use `/context` to inspect usage and `/compact` to compact now. A model whose context window Symphony does not know never compacts on its own.

## Sessions

Symphony Code saves conversations so you can inspect or continue work later. Sessions can include messages, tool activity, images, checkpoints, and compaction data; treat the archive as private project data.

### Resume a session

Open the interactive session picker:

```sh
symphony --resume
```

You can also use `/new` in the TUI to begin a fresh conversation. Conversations with a recorded workspace reopen in that workspace, including when selected from another directory. If that directory no longer exists, restore it before resuming. Older conversations without a recorded workspace use the current workspace. See the [CLI reference](reference.md#command-line-reference) for interrupted-run continuation options.

### Fork a conversation

In the terminal UI, run `/fork`. In Symphony Web, choose **Fork
session**. Either one copies the conversation through its latest completed turn
and opens that copy as a separate session. A turn that is still running is not
included. You can send a new prompt there without changing the original transcript.

Forking copies the conversation, not the Git worktree. Files on disk stay as they
are, and running jobs and subagents stay with the original. The [stdio
protocol](reference.md#fork-a-session)
exposes the same operation to other clients.

### Where data lives

By default, user-level data is stored below `~/.symphony/`; set `SYMPHONY_HOME` to use another home directory. Keep session archives out of version control and restrict access: they can contain prompts, private code, tool output, and image attachments.

Each session is a folder under `~/.symphony/sessions/v2/<session_id>/` (TUI sessions: `~/.symphony/tui/sessions/v2/`):

| File | Holds |
| --- | --- |
| `messages.jsonl` | The conversation, append-only: messages, compaction boundaries and completed-turn marks. A message that outlives a compaction is written once, then kept by its `seq` |
| `events.jsonl` | The event journal used to redraw history (never token deltas) |
| `session.json` | Client, workspace (for TUI sessions), title, message count, latest checkpoint, costs and fork lineage |
| `images/`, `artifacts/`, `memories/` | Image attachments, artifact references and session memory |
| `subscriptions.json` | The MCP events the session watches, and how far each one got |

Background results that have not reached the agent yet are kept in
`~/.symphony/inbox/inbox.sqlite3`, one row per result, keyed by session. The
folder is private to your user. A delivered row is deleted after 30 days; the
conversation keeps its own copy.

Sessions saved by releases before this format live outside `v2/` and are not opened; delete them when you no longer need them. Do not edit active session files by hand.

### Use sessions in an application

The generic harness exposes conversation state and a session identifier, but persistent session storage is a product concern. See the [harness guide](developer-guide.md#symphony-harness) for continuing runs and the [event reference](developer-guide.md#control-plane-events-overview) for run lifecycle events.

## Workspace tools

Symphony Code gives the model a set of tools for working in the selected workspace. Tools are capabilities: if one can read files or execute commands, the agent can use that capability as part of a task. Review actions and results; this is not a sandbox.

### Link another thread

Type `#` in the terminal or web composer to list your other threads, newest first. Keep typing to filter by title, move with `↑↓`, and press Enter or Tab to link one. Symphony inserts a handle such as `#fix-login-redirect-1a2b3c4d`, and you finish the prompt around it:

```text
Apply the same fix as #fix-login-redirect-1a2b3c4d to the signup page.
```

The handle stays in your message as plain text. The agent opens the thread with `read_thread`, starting from its latest messages and paging back when it needs more. It reads the saved thread at that moment, so a thread that is still running can be read again later. Linking does not copy the thread into your prompt, change it, or send anything to it.

The list holds the threads of the interface you are in: the terminal and the web app keep separate histories. A `#` that matches no thread, such as `#123`, is ordinary text.

### Available tools

| Tool | Use |
| --- | --- |
| `codemode` | Combine workspace calls in Python when [Code Mode](#code-mode) is enabled |
| `read_file` | Read text or images, or sample video frames |
| `write_file` | Create or replace a file |
| `patch` | Apply a targeted text change |
| `search` | Find files and matching text |
| `web_search` | Look up documentation and other pages on the web |
| `mcp` | List, describe and call tools on your [MCP servers](#mcp-servers) (only when one is configured) |
| `bash` | Run a shell command |
| `browser` | Inspect and test a local web app (bundled build-verify plugin) |
| `generate_image` | Generate an image file with your OpenAI or Gemini credentials |
| `create_artifact` | Present a workspace file or refresh its preview |
| `ask_user` | Request human input when the interface supports it |
| `read_thread` | Read a thread you [linked](#link-another-thread) with `#` |
| `spawn_agent`, `message_agent` | Delegate a bounded task to a child agent, and send it follow-ups |
| `memory`, `memory_search`, `memory_get` | Save, find and read [memory](#learning-and-memory) when it is enabled |

The exact tool schemas and options are defined in the coding-agent source and may change. The model generally chooses tools based on the task; it does not need users to specify an API call.

### Coding tools

`read_file`, `write_file`, `patch`, `bash`, `search`, `web_search` and `codemode` belong to the bundled `coding-tools` plugin. It is on by default. `symphony plugins disable coding-tools` takes them away from every profile, and a [profile](#agent-profiles) can name the plugin to get all of them. Approvals work the same either way. No other plugin can use this name or these tool names.

A tool that few tasks need costs one line instead of its full definition. The model is sent the everyday tools in full, and sees the rest (`web_search`, `browser` and the tools of plugins you install) as a name, its arguments and a line about it, inside `codemode`'s description. It calls them from a [Code Mode](#code-mode) script, where `tools.help("browser")` returns the full definition. The list does not change during a run, so the prompt cache holds. A profile without `codemode` gets every tool in full.

### Build and verify web apps

The bundled `build-verify` plugin gives the coding agent a real Chromium browser and a skill for testing its own frontend work. Ask Symphony to build or change a web interface and check the resulting user flow. The coding agent starts the app with its existing shell tool, opens the reported local URL, inspects the rendered accessibility tree, interacts with the page, checks expected behavior and runtime diagnostics, and fixes and verifies defects. Screenshots are returned as images and can be published as session artifacts.

Playwright is installed with Symphony Code. Its Chromium headless shell is downloaded on the first approved browser open if missing, not at CLI startup. The browser uses a temporary context, not your Chrome profile. The tool supports only an explicitly opened loopback HTTP(S) origin, with cross-origin requests filtered on a best-effort basis. Some apps using external APIs or CDNs may not work in this mode. Use disposable local test data.

Disable both the browser tool and its skill with `symphony plugins disable build-verify` (or re-enable with `symphony plugins enable build-verify`). Reload or restart the agent to apply the change. See [security](../SECURITY.md) for limitations.

### Code Mode

Code Mode is enabled by default and Monty is included with Symphony Code. To disable it, merge `{"tools":{"codemode":false}}` into `~/.symphony/config.json` and restart.

The model can still call tools directly. For a multi-file task it can send one Python script in the `code` field of `codemode`. Monty supports a subset of Python with top-level `await` and selected standard library modules. The workspace's installed packages are unavailable.

```python
import asyncio

paths = ["README.md", "coding_agent/README.md"]
files = await asyncio.gather(*[tools.read_file(path=p) for p in paths])
[p for p, content in zip(paths, files) if "MCP" in content]
```

Use keyword arguments and await calls. The model sees printed text, the final non-None expression (text or a JSON-compatible value) and errors. Each nested call inherits the outer activity, counts against the run limit, goes through normal approvals and can appear in events or logs. Catch `RuntimeError` to handle a tool failure. Writes completed before a failure persist.

Each script starts a fresh Monty worker with a 64 MiB heap limit, 60 seconds of its own time, up to 64 calls and 128,000 characters of output. Waiting for a tool or for your approval does not count toward the 60 seconds; each tool keeps its own timeout. Each batch allows 1 MiB of JSON arguments and 16 MiB of JSON results. A script only sees tools its own agent has, including the MCP gateway when configured. Tools retain their normal host access.

#### Calling MCP tools from Python

When an [MCP server](#mcp-servers) is configured, use `await mcp.list()` to discover tools or `await mcp.list("local")` to inspect one server. Use `await mcp.describe("local", "add")` to check the input schema before calling an unfamiliar tool. For a server named `local` with an `add` tool that returns a number as text, a script can compute a result before sending it to the model.

```python
total = await mcp.call("local", "add", {"a": 20, "b": 22})
int(total) + 1
```

These helpers use the same gateway as `tools.mcp(action=...)`. Listing and describing require no approval. Calls run serially under the current agent's approval policy. Treat server output as untrusted data. A denied call raises `RuntimeError`.

### Reading images and video

`read_file` returns images inline. Images larger than 2048 pixels on either side or over the configured output byte limit are resized or re-encoded; BMP and TIFF are re-encoded. When an animated image requires conversion, only its first frame is returned. Compressed image input is limited to 64 MiB, and unsafe decompression is rejected.

For video files (MP4, M4V, MOV, MKV, WebM, AVI, MPEG, MPG, OGV, TS), `read_file` samples evenly spaced JPEG frames, not audio or the complete video. Set `frames` (1–8, default 4), `start` and `end` (seconds, up to 86400; end defaults to duration). Labels show requested times; decoded frames may be later. Each frame is bounded to 768 pixels on either side and 2 MB. Both `ffmpeg` and `ffprobe` must be installed on PATH. Video files are fed to FFmpeg through a restricted pipe to prevent opening external resources.

### Questions

`ask_user` can ask one question or up to four independent questions. Options can
include descriptions and a `recommended` flag; questions can allow multiple
selections. In the TUI, a multi-question call opens one multi-step form: Tab or
←/→ switches steps, Enter records the answer and moves to the next step, and the
final Submit step reviews every answer before sending them as JSON keyed by
question id. Recommended options appear with `(Recommended)` and are highlighted
by default. Use ↑/↓ to choose; for multiple selections, use Space to toggle
choices. Type a custom answer instead when the options do not fit. Other hosts
receive one question event at a time; for a multi-select question, an answer may
be a JSON array of labels or a custom text answer. In unattended mode the tool
does not wait for input.

### Paths and shell commands

Relative paths use the chosen workspace as their base, but absolute paths and `~` paths are allowed. Bash runs with the permissions of the Symphony process. The workspace setting is **not a path jail**. Do not ask Symphony to inspect secrets or run a command you would not run yourself.

Interactive approval prompts can ask before selected operations. A harness used outside Symphony Code does not automatically provide those prompts. Read the [security policy](../SECURITY.md) before using unattended runs or untrusted workspaces.

### Artifacts

The bundled `create-artifact` skill guides the agent through creation, verification and presentation. Each deliverable lives in `.symphony/artifacts/<name>/` inside the workspace. The agent calls `create_artifact` with an HTML, CSV, JSON or image entry file. Editing a file alone no longer creates a preview. Present the same path again to refresh it. Keep the files in place because session history holds references only.

- **TUI:** each new artifact or version adds an `Artifact: <title>` row with its path. Click it to open the file with your system's default app.
- **Symphony Web:** the **Artifacts** button lists the session's artifacts and previews them: a website in a sandboxed frame (its scripts run, but cannot reach Symphony or your session), a CSV as a table, JSON as a collapsible tree and images in a viewer.
- **stdio hosts:** see `artifact_created`, `artifact_updated`, `artifacts_list` and `artifacts_get` in the [stdio protocol](reference.md#stdio-protocol).

### Web search

`web_search` needs no account or API key. It sends the query to [Exa](https://exa.ai)'s hosted search endpoint and returns titles, URLs, and text excerpts from the top results.

- **The query leaves your machine.** Symphony asks before each search and shows the exact query. See [tool approvals](#tool-approvals) to change that.
- **Results are untrusted web content.** They go into the model's context like any other tool output, so a page can try to steer the model. Review what the agent does after a search.
- **Keyless use is rate limited.** When the limit is hit the tool returns an error and the agent can retry. Set `EXA_API_KEY` in your environment or `.env` to use your own Exa account instead; usage is then billed by Exa to that account.
- **Turn it off** with `"tools": {"web_search": {"enabled": false}}` in `~/.symphony/config.json`. The tool is then not offered to the model at all.

The tool searches only. It does not fetch arbitrary URLs.

### MCP servers

Symphony connects to [Model Context Protocol](https://modelcontextprotocol.io) servers with the official MCP Python SDK, over **stdio**, **streamable HTTP**, and legacy **SSE**. The model reaches every server through one `mcp` tool: `list` shows the servers and their tools, `describe` returns one tool's input schema, and `call` runs it. Server schemas stay out of the system prompt, so adding servers does not grow every request.

Add servers from the command line or under `mcp.servers` in `~/.symphony/config.json`. Entries use the same shape as Claude Code's `.mcp.json`:

```sh
symphony mcp add files -- npx -y @modelcontextprotocol/server-filesystem ~/notes
symphony mcp add linear --url https://mcp.linear.app/mcp
symphony mcp add search --url https://example.com/sse --transport sse --header "Authorization: Bearer ${SEARCH_TOKEN}"
symphony mcp list            # connect to each server and show its state and tools
```

```json
{
  "mcp": {
    "servers": {
      "files": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "."], "env": {"LOG": "warn"}},
      "linear": {"type": "http", "url": "https://mcp.linear.app/mcp"},
      "search": {"type": "sse", "url": "https://example.com/sse", "headers": {"Authorization": "Bearer ${SEARCH_TOKEN}"}}
    }
  }
}
```

- A `command` means stdio; a `url` means streamable HTTP unless `type` is `sse`. `${VAR}` and `${VAR:-default}` in `url`, `env` and `headers` expand from the environment when the server connects, so tokens can stay out of the file. A stdio server starts in the workspace unless `cwd` is set, and its stderr goes to `~/.symphony/mcp/logs/<name>.log`.
- Per server: `enabled`, `tools` (offer only these tool names), `connect_timeout_seconds` (default 30), `timeout_seconds` per call (default 120), `oauth` and `oauth_scope`. `mcp.enabled: false` removes the tool and starts no server; `mcp.max_output_chars` caps a result (default 20,000).
- **Signing in.** A remote server that answers 401 and offers OAuth shows as *needs sign-in*. Symphony never opens a browser on its own: press `l` on it in `/mcp`, run `/mcp login <name>`, or `symphony mcp login <name>`. The SDK runs discovery, dynamic client registration and PKCE; the redirect lands on `http://127.0.0.1:33418` (`mcp.oauth_callback_port`). Tokens are saved to `~/.symphony/mcp/auth/<name>.json` (mode 0600), refreshed by the SDK, and tied to the server URL. `symphony mcp logout <name>` forgets them. A server with its own `Authorization` header skips OAuth.
- Servers connect in the background when the session starts. A server that fails or needs sign-in posts one notice in the transcript.
- `/mcp` opens a panel with every server: its state, transport, tools (with read-only and destructive hints), and the error when it failed. `↑↓` select, `r` reconnects, `l` signs in, `x` signs out. `/mcp reconnect|login|logout <name>` do the same from the composer.
- Each call shows as an `MCP server › tool` card with its arguments and result; open it for the full result, the arguments, the tool's input schema, and the raw call.
- A call can change things in another system, so it asks first, like `bash` (listing and describing never ask). Rules match `mcp:<server>/<tool>`: `"allow": ["mcp:linear/list_*"]` skips the prompt for those tools and `"deny": ["mcp:github/*"]` blocks a server. `approvals.require_for_mcp: false` stops the prompt. Results are data from that server and can carry prompt injection.

#### Watch events from a server

Some MCP servers can tell you when something happens, for example when an issue is opened. In the terminal app, a conversation can watch such an event and act on it. Only you can start or stop watching; the agent has no tool for it.

```text
/mcp events github
/mcp watch github issue.created repo=me/app -- read the issue and suggest labels
/mcp watching
/mcp unwatch issue.created
```

- `/mcp events <server>` lists the events and the filters each one takes. Servers that send events are marked `events` in the `/mcp` list and *Sends events* in the panel.
- `/mcp watch <server> <event> [key=value ...] [-- what to do]` starts watching. A filter value is read as JSON when it can be (`count=5`, `open=true`, `label="needs triage"`), and as text otherwise. Write `id="5"` for a number that must stay text. A repeated key makes a list. What follows `--` goes to the agent with every event.
- `/mcp watching` lists what this conversation watches and whether it is listening. `/mcp unwatch <id or event>` stops it.

When an event arrives, a notice reads `github · issue.created arrived`. If the conversation is idle, a run starts, under a notice that reads `Event received · continuing`; if a run is going, the event joins it at the next model turn. Such a run has the same approval rules and limits as one you start. It counts as an automatic run, so after five in a row Symphony stops, says how many events are waiting, and delivers them with your next message. See [background work](#background-work).

Symphony listens only while the conversation is open in the terminal app. It keeps its place, so when you open the conversation again it receives what happened meanwhile, if the server can replay it. If events may have been missed, a notice says so. When the server ends a subscription, Symphony stops and tells you why; run the same `/mcp watch` to try again. A fork does not copy what the original conversation watches. The list is saved in the session folder as `subscriptions.json`, readable only by your user.

The text of an event can be written by anyone who can, say, open an issue. The agent is told to treat it as information. Read [what an event can start](../SECURITY.md#important-deployment-boundaries) before you watch one with approvals turned off.

### Add a tool to your agent

For a custom harness application, wrap an explicit Python callable with `core_harness.Tool` and register it on the harness. See the [harness guide](developer-guide.md#symphony-harness) and [extension guide](developer-guide.md#extend-the-harness).

## Themes

Plugins can ship color themes. Symphony reads them as data; installing a theme never runs code.

### Use a theme from the Claude marketplace

[claude-themes](https://github.com/matcra587/claude-themes) publishes Dracula, Nord, Gruvbox and others as plugins:

```sh
symphony plugins marketplace add matcra587/claude-themes
symphony plugins add dracula@claude-themes
symphony themes list
symphony themes use dracula
```

Inside Symphony, `/theme` opens a picker. Moving the highlight previews each theme on the whole screen. Enter keeps it and Esc puts the old one back. `/theme dracula` switches without the picker.

The choice is saved as `theme` in `config.json` (`"default"` unless you change it) and is applied the next time Symphony starts. Names are `<plugin>:<Theme Name>`, such as `dracula:Dracula (ANSI)`. A bare name works when only one plugin has it.

`~/.symphony/theme.toml` (or `$SYMPHONY_HOME/theme.toml`) still wins. If that file exists, it replaces the chosen theme completely and the picker says so.

### What a plugin provides

A plugin's `themes/` directory holds one file per theme:

- `*.json` in the Claude theme format: a `base` (`dark`, `light`, `dark-ansi`, `light-ansi`, or a daltonized variant) and an `overrides` map of Claude color slots.
- `*.toml` in Symphony's own shape: an optional `name` and `base`, and a `[colors]` table with the same keys as `theme.toml`.

A file that cannot be read is listed by `symphony plugins list` and skipped; the other themes still load.

### How Claude slots map to Symphony colors

| Claude slot | Symphony color |
| --- | --- |
| `text` | `foreground` |
| `subtle` | `muted` |
| `inactive` | `muted_dim` |
| `promptBorder` | `edge` |
| `claude` | `accent` |
| `success` | `string` |
| `error` | `keyword`, `type_keywords` |
| `warning` | `number` |
| `diffAdded`, `diffRemoved` | `diff_added`, `diff_removed` |
| `selectionBg` | `overlay` |
| `userMessageBackground` | `surface` |
| `clawd_background` | `background` |

Claude's own `background` slot is not used: in Claude it colors background-task labels, not the screen. A slot the theme leaves unset, or sets to something that is not a color, keeps the value from the palette of its `base`. Colors may be `#rrggbb`, `rgb(r,g,b)`, `ansi:<name>` or `ansi256(n)`.

### ANSI themes

A theme whose base ends in `-ansi` uses your terminal's own palette, so it looks like your terminal's colors. It leaves the terminal background alone, and code is highlighted with the terminal's ANSI colors. Other themes derive code colors from their own palette: Claude has no syntax colors, so Symphony borrows the theme's subagent hues.

### Limits

A theme recolors the top bar, composer, footer, transcript and code, as well as diff lines, transcript selection and the tool details drawer. An open drawer follows a theme switch. Text already in the transcript keeps the colors it was written with. Some dialogs and other Rich-rendered elements still use fixed colors and do not follow the theme. Claude themes do not define every Symphony or syntax color, so missing colors are derived from available slots or the base palette rather than being an exact one-to-one match.

## Plugins

A plugin is a directory Symphony can install on your machine. It can add skills, which are instructions the model reads, and one addon, which is Python code Symphony loads. Installing copies the files. It does not run them. The addon runs later, while the plugin is enabled, with your user permissions.

### Install a plugin

From a shell, in any directory:

```sh
symphony plugins add ./my-plugin
symphony plugins add owner/repo
symphony plugins add https://github.com/owner/repo@v1
```

A source can be a local path, `owner/repo` on GitHub, or a git URL. Add `@ref` to the URL to select a branch, tag, or commit. If the plugin is inside a subdirectory of that source, add `--path DIR`.

To install from a marketplace, first add the catalog, then name the plugin:

```sh
symphony plugins marketplace add owner/marketplace-repo
symphony plugins add plugin-name@marketplace-name
```

The same commands work inside Symphony as `/plugins add ...`. A change reloads the running session's skills and plugins. `/reload` does the same refresh, and also reloads MCP servers. `/mcp reload` reloads only the saved MCP server list.

### Where it is stored

`symphony plugins add` copies the plugin into the Symphony home (`~/.symphony`, or `$SYMPHONY_HOME` if that is set):

```text
~/.symphony/plugins/state.json
~/.symphony/plugins/marketplaces/<marketplace>/
~/.symphony/plugins/cache/<marketplace>/<plugin>/<version>/
```

`state.json` records what is installed and whether each plugin is enabled. Marketplace catalogs are copied under `marketplaces/`. The plugin files themselves are under `cache/`. Plugins installed without a marketplace use `direct` as the marketplace name.

A plugin checked into a project is not copied. Symphony finds it in `.symphony/plugins/<name>/` or `.agents/plugins/<name>/` in the workspace, then in parent directories up to the git root. It also looks in `~/.symphony/plugins/` and `~/.agents/plugins/` for plugins kept there by hand. The first plugin with a given name wins.

### Turn a plugin on or off

A newly installed plugin is enabled. While it is enabled, Symphony loads its skills and its addon. Disable it to stop both:

```sh
symphony plugins list
symphony plugins disable my-plugin
symphony plugins enable my-plugin
symphony plugins update my-plugin
symphony plugins remove my-plugin
```

`update` fetches the recorded source again and keeps the enabled state. `remove` deletes a plugin installed with `plugins add`; it does not delete a plugin that lives in your project. `plugins.enabled: false` in `~/.symphony/config.json` turns every plugin off.

### What a plugin looks like

Symphony reads the first manifest it finds, in this order: `plugin.json`, `.codex-plugin/plugin.json`, `.claude-plugin/plugin.json`, or `.cursor-plugin/plugin.json`.

```text
my-plugin/
├── plugin.json
├── skills/
│   └── review/
│       └── SKILL.md
└── addons/
    └── review_notes/
        └── addon.py
```

```json
{
  "name": "my-plugin",
  "version": "1.0.0",
  "description": "Review notes for the current change.",
  "skills": "./skills/",
  "extensions": {"symphony": {"addons": "./addons"}}
}
```

`name` is required. It starts with a letter or number and then contains at most 63 more letters, numbers, dots, underscores, or hyphens. `skills` defaults to `./skills/` and must stay inside the plugin. `extensions.symphony.addons` points at the addon directory and defaults to `addons`.

`extensions.symphony.tools` describes the tools the addon registers. Every part is optional:

```json
"tools": {
  "deploy": {
    "access": "run",
    "load": "listed",
    "summary": "Deploy a branch to staging.",
    "show": {"label": "Deploy", "kind": "run", "subject": ["branch"], "wants": "deploy"}
  }
}
```

`access` says what a call does (`read`, `write`, `run`, or `none` when it only makes other calls), so a host can apply its permissions. A host should treat a tool that says nothing as the strictest. `load` is `listed` by default, which sends the model one line about the tool, or `full`. `summary` is that line; without it, it is the first sentence of the tool's description. `show` tells an app how to display a call: a label, a kind (`read`, `search`, `edit`, `run`, `other`), and the names of the arguments that say what it is about.

A skill is a `SKILL.md` file:

```markdown
---
name: review
description: Review the current diff before finishing.
---

Read the diff and report bugs before making any further edits.
```

Symphony puts the skill's name, description, and path in the prompt. The model reads the rest of the file with `read_file` when the task matches. A plugin skill is named `my-plugin:review`.

An addon is a directory under the declared addon root. It contains `addon.py` with a `setup(api)` function. See [Extending the harness](developer-guide.md#extend-the-harness) for the addon API. An addon runs with your permissions; enabling the plugin is the decision to allow that. Symphony does not sandbox it.

### Themes

A `themes/` directory holds color themes: `*.json` in the Claude theme format, or `*.toml` in Symphony's `theme.toml` shape. They are named `my-plugin:Theme Name` and chosen with `/theme` or `symphony themes use`. See [Themes](#themes).

### What else is ignored

Symphony does not load every part another coding agent might ship in a plugin. Agents, slash commands, hooks, automations, MCP servers, apps, language servers, and output styles are skipped. To use a plugin's MCP server, add it with `symphony mcp add` (see [MCP servers](#mcp-servers)). `symphony plugins list` and `/plugins` show each skipped part and why. The plugin's skills and Symphony addon still load.

### Make one locally

Create the tree above, then run:

```sh
symphony plugins add /absolute/path/to/my-plugin
symphony plugins list
```

The list shows the plugin's version, enabled state, scope, skill count, path, and anything Symphony skipped. Disable it with `symphony plugins disable my-plugin` if you do not want its code loaded.

## Learning and memory

Symphony Code retains selected lessons between tasks, then lets the agent retrieve relevant memory on demand in later runs. Learning is on by default. It is agent behavior, not part of the generic harness, and it is not a source of trusted instructions. Turn it off with `--no-learning` or `"learning": {"enabled": false, "max_lessons": 200}` in `~/.symphony/config.json`. A file that only stores `"enabled": false` is the old default and is turned back on at launch.

### What to expect

The learning add-on can capture run evidence, prepare and consolidate candidate lessons, and expose relevant memory for a later task through `memory_search` and `memory_get`. Notes are not automatically inserted into model requests, so background updates do not rewrite cached conversation history. It asks the current agent model to prioritize user preferences, corrections, and decisions not readily recoverable from the repository, and to skip temporary status and facts already in source or documentation. Extraction is selective and model-generated, so it can still miss useful facts or retain stale ones. Stored material is reference data: check it when it matters and do not treat it as policy. Memory scopes and settings are controlled by the coding agent configuration.

The `/learning` command opens the learning interface. Session facts are markdown files in that session's `memories/` directory (`MEMORY.md`). Preferences that apply across sessions stay in `~/.symphony/memories/global/`. Use `/learning` to inspect those files rather than assuming every past conversation is automatically searched or replayed.

### Privacy and controls

Learning data may summarize project work or preferences. Review storage before sharing a machine or workspace. See [Sessions](#sessions) for conversation archive privacy and [Security](../SECURITY.md) for the memory trust boundary.

### Implementation details

The [learning-flow guide](developer-guide.md#learning-pipeline-implementation-guide) describes capture, consolidation, scopes, retrieval, and implementation ownership for developers. For other persistent context behavior, see [configuration](#configure-symphony-code).
