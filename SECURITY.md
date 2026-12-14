# Security policy

## Report a vulnerability

Do not open a public issue for a security problem. Email **sarthakchauhann@gmail.com** with the subject `[symphony security]`. Include the affected package (`symphony-core`, `symphony-harness`, `symphony-code`, `core-server`, or a commit on `main`), impact, reproduction steps, and (if available) a suggested fix. You should receive an acknowledgement within a few days. Please allow time for a fix before disclosing details. If GitHub private vulnerability reporting is enabled, the repository's **Security → Report a vulnerability** form is also appropriate.

## Supported versions

Symphony is pre-1.0. The supported PyPI release is **0.0.1** of `symphony-core`, `symphony-harness`, and `symphony-code`. Security fixes land on `main` and in a later release when one is published. `core-server` (prepared for 0.0.1, not uploaded yet) and `symphony-browser` have no PyPI release; fixes for them are on `main` only.

## Important deployment boundaries

Symphony runs model-directed actions using the permissions of the process running it. **It is not a sandbox.**

- `symphony-code` can read and write paths accessible to your user, run shell commands, and start child agents. The workspace is a default working directory, not a filesystem jail; absolute and home-relative paths are allowed.
- There is no plan mode or separate plan-approval gate. Asking the agent to plan in conversation does not restrict its tools. Normal tool approval rules still apply. Legacy sessions recorded in plan mode must not silently resume with write-capable tools.
- Approval prompts are a product-level review mechanism, not isolation. A bare `CoreHarness` has no approval policy. Plugins execute Python code with your permissions when explicitly enabled and authorized.
- `web_search` sends the model-written query to Exa's hosted search endpoint (`mcp.exa.ai`), with `EXA_API_KEY` as a header when that variable is set. It sends no files and no workspace path. An approval prompt shows the exact query before each search, and `approvals.allow` / `approvals.deny` match it as `web_search:<query>`. Child agents skip that prompt as they skip every other one, and unattended runs approve it automatically. A query is free text, so a model that has read a secret can put it in one; the prompt is the only check on that. Results are third-party web content placed in the model's context: treat them as untrusted input that can carry prompt injection. Set `tools.web_search.enabled` to `false` to remove the tool.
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

`generate_ui` cards in the native terminal client are drawn inside the transcript, never in the
approval card's place. Their buttons only return a result and the card's state to the model, or post
an ordinary chat message (`[ui <id>] ...`): they cannot answer an approval, run a command or change a
file. Their `$calc` expressions run in the client's own interpreter, never as code, and the server
rejects specs whose text holds terminal control characters. Components that user addons register are
data (json-render templates), expanded on the server; the addon's Python code runs with your
permissions like any addon. A card can still be made to look like anything,
including a prompt from Symphony, so read approvals in the approval card under the transcript.

`symphony` itself now runs the same server for its terminal client (`symphony serve` runs it alone), with the same loopback-only binding and per-launch capability, which it passes to the client it starts through the environment. The agent, its tools and its approval and deny rules run in the server process; the client shows the server's approval prompts and sends the person's answer back. An interrupt from a client is reported as `user_cancel`. `symphony --classic` keeps the agent in the TUI's own process. The client reads an image only from a path you paste or drop into the composer, and sends it to that server with the message. Steering a running turn and messaging a subagent from its screen add ordinary user messages; neither answers an approval. Copying (Ctrl+Y, the drawer's copy) writes to the clipboard through the terminal's OSC 52 sequence, which some terminals forward to a remote host's clipboard over SSH.
