---
name: symphony-tui-e2e
description: Test a Symphony TUI workflow in a real pseudo-terminal and provide a recorded MP4 video.
args:
  - name: scenario
    type: string
    description: The user workflow to test.
    required: true
  - name: size
    type: string
    description: Terminal size as COLSxROWS.
    default: 100x32
---

# Test a TUI scenario

1. Identify the user's actions and the visible result. Inspect the relevant TUI code and existing tests.
2. Run the real app as a subprocess in a pseudo-terminal. Send the actual keystrokes, wait for visible screen states with a timeout, and assert the result. Use an isolated temporary workspace (`HOME`, `SYMPHONY_HOME`); never use real provider credentials in automated tests. When testing public-data features (such as live `https://models.dev/api.json` catalog discovery), fetch real public data while keeping LLM provider inference scripted unless live inference is explicitly requested.
3. Capture terminal output with Pyte and record an **MP4 only** (H.264 / `yuv420p` with `+faststart`). **Never encode, convert to, or fall back to `.gif` files or SVG slideshows.** Because `save_artifact` (`kind: image`) rejects `.mp4`, always package the `.mp4` with an `index.html` `<video>` player (no `.gif` files in the folder), inspect a representative decoded PNG frame from the MP4, and publish the versioned HTML player folder with `save_artifact` (`kind: html`). Give the user the artifact link and version.
4. Report what passed, what the user can see, what used real data, and what was mocked/scripted. A Pyte recording reconstructs terminal cells; it is not a desktop screen capture. Scripted providers do not verify live model account access.

## Working examples

From the repository root, run either built-in scenario:

```sh
# Subagent model selection (default, fully offline scripted provider)
uv run python .agents/skills/symphony-tui-e2e/scripts/drive_tui.py --size 100x32

# Dynamic model catalog discovery using live https://models.dev/api.json data
uv run python .agents/skills/symphony-tui-e2e/scripts/drive_tui.py --scenario dynamic-models --size 110x34 --output artifacts/tui-e2e-models

# Turn recap after a completed tool-using response; superseded recaps are cancelled
uv run python .agents/skills/symphony-tui-e2e/scripts/drive_tui.py --scenario recap --size 110x34 --output artifacts/tui-e2e-recap

# Provider plan usage for ChatGPT and Grok (offline simulated HTTP responses)
uv run python .agents/skills/symphony-tui-e2e/scripts/drive_tui.py --scenario usage --size 110x40 --output artifacts/tui-e2e-usage

# A background job started with on_close=wake continues the idle session (offline scripted provider)
uv run python .agents/skills/symphony-tui-e2e/scripts/drive_tui.py --scenario wake --size 110x34 --output artifacts/tui-e2e-wake

# Queue two messages, steer one, cancel with another undelivered, then edit it (offline scripted provider)
uv run python .agents/skills/symphony-tui-e2e/scripts/drive_tui.py --scenario steer --size 110x34 --timeout 60 --output artifacts/tui-e2e-steer

# Real MCP servers (stdio, SSE, one missing), two approved mcp calls, then the /mcp panel
uv run python .agents/skills/symphony-tui-e2e/scripts/drive_tui.py --scenario mcp --size 110x36 --timeout 90 --output artifacts/tui-e2e-mcp
```

- `subagent` starts `CodingAgentApp` on a PTY, submits a prompt, opens the subagent inspector, verifies the visible child model and recorded provider requests, and prints the MP4 path and versioned HTML player folder.
- `recap` submits three prompts, checks a recap after the first and third, and verifies that a new prompt cancels the pending second recap before foreground inference starts.
- `usage` opens /usage, changes the ChatGPT activity period, scrolls the breakdown, switches to Grok and checks credits, refreshes both accounts, then closes the screen.
- `wake` submits a prompt whose scripted reply starts a real `sleep 3; echo build-ok` background job with `on_close: "wake"`, waits for that run to finish, then verifies that the job's exit notice, the `Background work finished · continuing` notice and an automatic reply appear without another prompt, and that the third provider request carried the job's inbox report.
- `steer` queues two messages during a run, sends the first with Enter on an empty composer, checks that the next model call carries it and that the second starts its own run, then steers with `Ctrl+Enter`, cancels before delivery, and pulls the message that is still waiting back with `↑`.
- `mcp` writes a `config.json` with a stdio fixture server, an SSE fixture server and a server whose command is missing, then checks the failure notice, approves two `mcp` calls, verifies the tool results the scripted provider received, and opens `/mcp` (saving `mcp-*.png` stills beside the MP4).
- `dynamic-models` unregisters the latest Astra and Gemini 4 models before launch, lets `CodingAgentApp`'s real background subprocess fetch live `https://models.dev/api.json` data, drives `/model` filtering and switching in the PTY, submits a prompt on `openai:gpt-6.2-astra` (scripted LLM reply), and outputs an MP4 + HTML player.

All require macOS/Linux, Pyte, Pillow and `ffmpeg`; use `uv sync --all-packages` if workspace packages are missing. The script enforces `.mp4`-only video output and rejects `.gif` targets or `.gif` files in the player folder.

To test another scenario, copy or adapt `scripts/drive_tui.py`: replace its scripted response, prompt, keystrokes and visible assertions with those for the requested flow. Use a separate `--output` directory to preserve earlier evidence. Do not set private widget state to simulate user actions. Keep error paths nonzero, save the last screen, and clean up the process.

Inspect a decoded video frame (the first frame may be blank):

```sh
ffmpeg -y -ss 2 -i <video.mp4> -frames:v 1 <frame.png>
```

Open the frame with `read_file`. Publish the printed artifact folder with `save_artifact` (`kind: html`). If the run fails, inspect `<scenario>-failure.txt`, report the failure, and do not present it as a successful run.
