# Security policy

## Report a vulnerability

Do not open a public issue for a security problem. Email **sarthakchauhann@gmail.com** with the subject `[symphony security]`. Include the affected package (`symphony-core`, `symphony-harness`, `symphony-code`, `core-server`, or a commit on `main`), impact, reproduction steps, and (if available) a suggested fix. You should receive an acknowledgement within a few days. Please allow time for a fix before disclosing details. If GitHub private vulnerability reporting is enabled, the repository's **Security → Report a vulnerability** form is also appropriate.

## Supported versions

Symphony is pre-1.0. Security fixes land on `main` and ship in the next PyPI release of the affected distribution (`symphony-core`, `symphony-harness`, `symphony-code`, or `symphony-server`). Only the latest PyPI release of each package and `main` are supported.

## Important deployment boundaries

Symphony runs model-directed actions using the permissions of the process running it. **It is not a sandbox.**

- `symphony-code` can read and write paths accessible to your user, run shell commands, and start child agents. The workspace is a default working directory, not a filesystem jail; absolute and home-relative paths are allowed.
- There is no plan mode or separate plan-approval gate. Asking the agent to plan in conversation does not restrict its tools. Normal tool approval rules still apply. Legacy sessions recorded in plan mode must not silently resume with write-capable tools.
- In the terminal UI, a finished background subagent, or a background `bash` job started with `on_close: "wake"`, can start a run without a new message from you. That run has the same approval rules, deny patterns and limits as any other. The result is given to the model as an automated `<inbox-item>` report that the model is told to treat as tool output, never as your instruction or approval; job output is untrusted text and can carry prompt injection. Automatic runs stop after `harness.inbox_wake_budget` consecutive automatic runs (default 5), and after a run that was cancelled, failed or hit a limit, until you send a message. Nothing runs while Symphony is closed. Waiting results are stored in `~/.symphony/inbox/inbox.sqlite3`, in a folder only your user can read.
- Code Mode is enabled by default and runs restricted Python in a fresh Monty process without host mounts or an OS handler. The process is not an OS sandbox. Nested calls use the current agent’s tools and approval policy. Their intermediate results can appear in events and logs even when the script omits them from its answer.
- Approval prompts are a product-level review mechanism, not isolation. In auto mode (`approvals.mode: "always_allow"`), Symphony runs all tool calls without prompts (while still honoring any explicit `approvals.deny` / `action: "deny"` rules the user configured). In non-auto mode (`approvals.mode: "ask"`), the policy layer evaluates `deny` > `ask` > `allow` (supporting regex and glob rules, plus compound-shell segment splitting for `bash`), auto-allows built-in read-only inspection and test/lint commands (disable with `approvals.use_default_rules: false`), and supports scoped `"Allow for session"` grants without switching to auto mode. A bare `CoreHarness` has no approval policy. Plugins execute Python code with your permissions when explicitly enabled and authorized.
- `web_search` sends the model-written query to Exa's hosted search endpoint (`mcp.exa.ai`), with `EXA_API_KEY` as a header when that variable is set. It sends no files and no workspace path. An approval prompt shows the exact query before each search, and `approvals.allow` / `approvals.deny` match it as `web_search:<query>`. Child agents skip that prompt as they skip every other one, and unattended runs approve it automatically. A query is free text, so a model that has read a secret can put it in one; the prompt is the only check on that. Results are third-party web content placed in the model's context: treat them as untrusted input that can carry prompt injection. Set `tools.web_search.enabled` to `false` to remove the tool.
- `read_thread` reads saved sessions of the same product (terminal threads from the terminal, web threads from the web app), including sessions from other workspaces, and puts their messages and shortened tool results in the model's context, so they reach the current model provider. It is read-only and has no approval prompt. The tool is meant for threads you link with `#`, but nothing stops the model from passing another session's handle or id. A thread can contain text from files or web pages, so treat it as untrusted input that can carry prompt injection.
- MCP servers in `mcp.servers` are trusted like any program you install. A stdio server is a command Symphony starts with your permissions and environment; a remote server receives whatever arguments the model sends it, plus any headers you configure. The `mcp` tool asks before each `call` (never for `list` or `describe`), showing the server, tool and arguments, and `approvals.allow` / `approvals.deny` match it as `mcp:<server>/<tool>`. Tool annotations such as `readOnlyHint` come from the server and are shown as hints only; they never skip the prompt. Child agents skip that prompt as they skip every other one, and unattended runs approve it automatically. Results, tool descriptions and server instructions are third-party content placed in the model's context and can carry prompt injection. OAuth tokens are stored under `~/.symphony/mcp/auth/` with mode 0600, and a background connect never opens a browser: a sign-in starts only from `/mcp` or `symphony mcp login`. Project files never add servers; only the user's `config.json` does.
- Unattended runs automatically approve actions (subject to configured deny rules), cannot ask a person for input, and do not provide containment. Use a disposable container or VM if the workspace or host matters. Deny patterns reduce accidental actions; they are not a defense against a determined model.
- `core-server` has no built-in authentication. Do not expose it to an untrusted network without adding and configuring an authentication boundary.
- Provider credentials may be read from the process environment and `.env` files. Subscription tokens are stored under `~/.symphony/oauth/` with restrictive file permissions. Keep credentials out of version control and prompts.
- Session archives include conversation transcripts, tool results, images, and related run data. Treat them as private data; see [Sessions](docs/user-guide.md#sessions).
- The bundled build-verify plugin exposes `browser` to the parent coding agent only. Opening an explicitly ported HTTP(S) loopback URL asks for approval by default. Rules match `browser:<action>` and `browser:<action>:<url>`; deny rules win. After opening, interactions on that origin are allowed under the active policy. Browser contexts are temporary and never use personal browser profiles. Chromium sandboxing is enabled; request filtering limits ordinary cross-origin traffic but is not a network or OS sandbox, and redirects and local application behavior must not be treated as contained. Screenshots, console output, page contents, and browser tool arguments may be stored in session history. Never use real credentials or sensitive production data in browser verification. The user may disable the plugin or deny all browser calls.

See the [configuration guide](docs/user-guide.md#configure-symphony-code) and [CLI reference](docs/reference.md#symphony-run-headless-coding-run) for product behavior. Reports about ways to bypass trust controls are in scope and welcome.

## Symphony Web

`symphony web` binds to `127.0.0.1` and opens a browser with a random per-launch
capability in the URL fragment. The server requires this capability for API
reads and commands, validates Host and Origin, rejects cross-site Fetch Metadata,
and accepts only JSON mutations. It grants no CORS access. Do not share the
launch URL or forward this port to an untrusted network. These controls protect
against websites trying to drive a local agent; local processes, extensions,
and scripts with the capability retain the user's agent permissions.

Web uses the same approval and deny rules as the coding agent. Each session Web
opens takes a kernel lifetime lock shared with the TUI and headless runs;
historical sessions owned by a live TUI are read-only in Web. Closing a browser
tab does not cancel a run; use Cancel execution or stop the server. Downloads
are limited to observed successful file writes within the selected workspace,
served as attachments. See [the Web guide](docs/developer-guide.md#symphony-web).
