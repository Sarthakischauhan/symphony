# Security policy

## Report a vulnerability

Do not open a public issue for a security problem. Email **sarthakchauhann@gmail.com** with the subject `[symphony security]`. Include the affected package (`symphony-core`, `symphony-harness`, `symphony-code`, `core-server`, or a commit on `main`), impact, reproduction steps, and (if available) a suggested fix. You should receive an acknowledgement within a few days. Please allow time for a fix before disclosing details. If GitHub private vulnerability reporting is enabled, the repository's **Security → Report a vulnerability** form is also appropriate.

## Supported versions

Symphony is pre-1.0. The supported PyPI release is **0.0.1** of `symphony-core`, `symphony-harness`, and `symphony-code`. Security fixes land on `main` and in a later release when one is published. `core-server` (prepared for 0.0.1, not uploaded yet) and `symphony-browser` have no PyPI release; fixes for them are on `main` only.

## Important deployment boundaries

Symphony runs model-directed actions using the permissions of the process running it. **It is not a sandbox.** The one exception is a [sandbox session](#sandbox-sessions), whose commands and files live in an E2B sandbox.

- `symphony-code` can read and write paths accessible to your user, run shell commands, and start child agents. The workspace is a default working directory, not a filesystem jail; absolute and home-relative paths are allowed.
- There is no plan mode or separate plan-approval gate. Asking the agent to plan in conversation does not restrict its tools. Normal tool approval rules still apply. Legacy sessions recorded in plan mode must not silently resume with write-capable tools.
- In the terminal UI, a finished background subagent, or a background `bash` job started with `on_close: "wake"`, can start a run without a new message from you. That run has the same approval rules, deny patterns and limits as any other. The result is given to the model as an automated `<inbox-item>` report that the model is told to treat as tool output, never as your instruction or approval; job output is untrusted text and can carry prompt injection. Automatic runs stop after `harness.inbox_wake_budget` consecutive automatic runs (default 5), and after a run that was cancelled, failed or hit a limit, until you send a message. Nothing runs while Symphony is closed. Waiting results are stored in `~/.symphony/inbox/inbox.sqlite3`, in a folder only your user can read.
- Code Mode is enabled by default and runs restricted Python in a fresh Monty process without host mounts or an OS handler. The process is not an OS sandbox. Nested calls use the current agent’s tools and approval policy. Their intermediate results can appear in events and logs even when the script omits them from its answer.
- Approval prompts are a product-level review mechanism, not isolation. A bare `CoreHarness` has no approval policy. Plugins execute Python code with your permissions when explicitly enabled and authorized.
- `web_search` sends the model-written query to Exa's hosted search endpoint (`mcp.exa.ai`), with `EXA_API_KEY` as a header when that variable is set. It sends no files and no workspace path. An approval prompt shows the exact query before each search, and `approvals.allow` / `approvals.deny` match it as `web_search:<query>`. Child agents skip that prompt as they skip every other one, and unattended runs approve it automatically. A query is free text, so a model that has read a secret can put it in one; the prompt is the only check on that. Results are third-party web content placed in the model's context: treat them as untrusted input that can carry prompt injection. Set `tools.web_search.enabled` to `false` to remove the tool.
- MCP servers in `mcp.servers` are trusted like any program you install. A stdio server is a command Symphony starts with your permissions and environment; a remote server receives whatever arguments the model sends it, plus any headers you configure. The `mcp` tool asks before each `call` (never for `list` or `describe`), showing the server, tool and arguments, and `approvals.allow` / `approvals.deny` match it as `mcp:<server>/<tool>`. Tool annotations such as `readOnlyHint` come from the server and are shown as hints only; they never skip the prompt. Child agents skip that prompt as they skip every other one, and unattended runs approve it automatically. Results, tool descriptions and server instructions are third-party content placed in the model's context and can carry prompt injection. OAuth tokens are stored under `~/.symphony/mcp/auth/` with mode 0600, and a background connect never opens a browser: a sign-in starts only from `/mcp` or `symphony mcp login`. Project files never add servers; only the user's `config.json` does.
- Unattended runs automatically approve actions (subject to configured deny rules), cannot ask a person for input, and do not provide containment. Use a disposable container or VM if the workspace or host matters. Deny patterns reduce accidental actions; they are not a defense against a determined model.
- `core-server` has no built-in authentication. Do not expose it to an untrusted network without adding and configuring an authentication boundary.
- Provider credentials may be read from the process environment and `.env` files. Subscription tokens are stored under `~/.symphony/oauth/` with restrictive file permissions. Keep credentials out of version control and prompts.
- Session archives include conversation transcripts, tool results, images, and related run data. Treat them as private data; see [Sessions](docs/user-guide.md#sessions).
- Browser agent prompts may be included in event streams and traces. Never put credentials in a browser task. Password-like page fields are masked, but this does not make arbitrary website content trustworthy.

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

### Server mode

`symphony web --server-origin` serves the Symphony app instead of a local
browser. It answers only to that exact origin and Host, and every API request
needs `Authorization: Bearer` with the token from the token file. The file must
be readable by you alone. It is read on each request, so replacing it revokes
the old token at once. Tokens are never accepted in a URL and are not logged.

Anyone with the token can do what the server can do: start sessions, read every
saved session, and answer approvals. With `--executor local`, that includes
running commands on the server with your permissions. There is one token and no
separate accounts, and failed attempts are not rate limited. Keep the server on
a private network such as a tailnet. It listens on `127.0.0.1` unless you pass
`--host`, and it does not provide TLS itself.

### Sandbox sessions

With `--executor e2b`, each session's shell commands and file tools run in its
own E2B sandbox, on a clone of one repository from `sandbox.allowed_repos`.

What this isolates:

- Commands and file edits cannot reach the server's files, processes or environment. They run without approval prompts for that reason.
- Model keys, the E2B key and the GitHub token stay on the server. Nothing from the server's environment is passed to a sandbox. The server clones a private repository itself and uploads it without the token.
- Outgoing connections are limited to `sandbox.allowed_hosts`: GitHub, PyPI and npm by default. Other hosts are blocked, not offered for approval.
- A pull request always needs your approval, whatever the approval mode. The question lists the files, and exactly those contents are sent.
- MCP calls and web searches always ask in a sandbox session, including calls made by subagents, unless an `approvals.allow` rule matches.

What it does not isolate:

- The allowed hosts accept uploads. Code in the sandbox can send your repository's contents to GitHub, PyPI or npm if it brings its own credentials. Do not treat the allowlist as protection against deliberate leaks.
- E2B runs the sandboxes and holds your repository's files while a session exists. A paused sandbox keeps its files and memory until you delete the session.
- Files, command output and web pages can carry prompt injection. The agent can act on it inside the sandbox, and can ask you to approve something outside it.
- MCP servers, web search, memory and Code Mode's script worker still run on the server.
- `harness` limits bound a run's length. There is no budget in money; set one with E2B and your model provider.
