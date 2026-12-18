# Run Symphony as a server

This sets up one Linux machine that holds your sessions, model keys and GitHub token. Agents' commands run in E2B sandboxes, and you connect from the Symphony app over your tailnet. The server listens on loopback only; Tailscale provides HTTPS.

You need a Linux machine with systemd and [uv](https://docs.astral.sh/uv/), a tailnet with HTTPS certificates enabled, an [E2B](https://e2b.dev) API key, and a model provider key.

## 1. Install

```sh
uv tool install 'symphony-code[e2b]'
```

Server mode needs a release that contains it; see the [changelog](../CHANGELOG.md).

## 2. Add the keys

Create `~/.config/symphony/server.env` with mode 600:

```sh
SYMPHONY_SERVER_ORIGIN=https://machine.tailnet.ts.net
E2B_API_KEY=...
ANTHROPIC_API_KEY=...
```

Use this machine's own tailnet name. Put your GitHub token in `~/.config/symphony/github-token`, also with mode 600. A fine-grained token limited to the repositories you allow is enough: **Contents** and **Pull requests**, both read and write. The service passes it to Symphony as a systemd credential, and it never enters a sandbox.

The unit needs that file to exist. If you only use public repositories and do not open pull requests, remove its `LoadCredential` line.

## 3. Choose the repositories

In `~/.symphony/config.json`:

```json
{
  "sandbox": {
    "allowed_repos": ["owner/name"]
  },
  "mcp": {
    "servers": {
      "github": {
        "type": "http",
        "url": "https://api.githubcopilot.com/mcp/",
        "headers": {"Authorization": "Bearer ${GITHUB_TOKEN}"},
        "oauth": false
      }
    }
  }
}
```

The `github` server is what opens pull requests. Without it, sessions still work and the app is told that pull requests are unavailable. All settings are in the [user guide](../docs/user-guide.md#sandbox-sessions).

## 4. Build the sandbox template

Run this once, in the tool's own environment, with `E2B_API_KEY` set:

```sh
"$(uv tool dir)/symphony-code/bin/python" -m coding_agent.sandbox.template
```

It builds an image named `symphony-sandbox` with git, Python, uv, Node.js, ripgrep and compilers. To use another name, pass `--name` and set `SYMPHONY_E2B_TEMPLATE` in `server.env`.

## 5. Create the access token

```sh
symphony web token new
```

It writes `~/.config/symphony/token` and prints the token once. Enter it in the app. Running the command again replaces the token, and the old one stops working immediately.

## 6. Start the service

```sh
mkdir -p ~/.config/systemd/user
cp deploy/symphony-web.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now symphony-web
loginctl enable-linger "$USER"
tailscale serve --bg 8787
```

`enable-linger` keeps the service running after you log out. `tailscale serve` publishes it to your tailnet only. Do not use `tailscale funnel`, which would publish it to the internet.

## 7. Check it

```sh
ORIGIN=https://machine.tailnet.ts.net
curl -s -o /dev/null -w '%{http_code}\n' "$ORIGIN/api/info"
printf 'header = "Authorization: Bearer %s"\n' "$(cat ~/.config/symphony/token)" | curl -s -K - "$ORIGIN/api/info"
```

The first command prints `401`. The second prints the server's `capabilities` and `allowed_repos`. The token goes through standard input so that it does not appear in the process list.

Read the logs with `journalctl --user -u symphony-web`. They contain no tokens.

## What it costs

A sandbox is billed while it runs. It pauses after 15 minutes without use (`sandbox.idle_seconds`), when the service stops, and resumes on the next command. Deleting a session deletes its sandbox. Set spending limits in your E2B and model provider accounts; Symphony does not enforce a budget in money.
