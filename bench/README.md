# Symphony bench

Headless `symphony bench` plus a Harbor Docker adapter. Sanity pack: produce a
patch and a container exit. The grader owns pass/fail. 70+ is not a v1 exit.

No gold or test patches are baked into the agent image.

## Image

From the repo root:

```sh
docker build -f bench/Dockerfile -t symphony-bench:latest .
```

The image is slim Python, `uv sync --frozen`, and the entrypoint is the headless
CLI. Mount the trial workspace at `/testbed`. Pass the instruction as a file.
Provider keys are environment variables; there is no TUI on this path.

```sh
docker run --rm \
  -v "$PWD/workspace:/testbed" \
  -v "$PWD/instruction.md:/instruction.md:ro" \
  -e ANTHROPIC_API_KEY \
  symphony-bench:latest \
  --instruction /instruction.md
```

On exit the workspace contains `workspace.patch` (git diff from start) and
`result.json` `{ok, turns, error?}`. Exit 0 means the agent finished cleanly.

## CLI

```sh
uv run --package symphony-code symphony bench \
  --workspace /testbed \
  --instruction instruction.md \
  --model anthropic:claude-sonnet-5 \
  --max-turns 24 \
  --timeout 900 \
  --personality direct
```

`--personality` is `direct` or `precise` only (no picker).
`--instruction -` (or omitted) reads stdin.

Pinned model and timeouts: [`config.toml`](config.toml).

## Harbor smoke

Agent name is `symphony`. Harbor custom agents take an import path.

```sh
export ANTHROPIC_API_KEY=...
PYTHONPATH=. harbor run --dataset swebench-verified \
  --agent bench.agent:SymphonyAgent \
  --model anthropic/claude-sonnet-5 \
  --include-task-name astropy__astropy-12907 \
  --n-concurrent 1
```

The adapter maps a trial to:

```text
docker run -v workspace:/testbed … symphony-bench:latest --instruction /instruction.md
```

and copies `workspace.patch` to the Harbor trial directory.

Pinned SWE-bench Verified ids: [`smoke_ids.txt`](smoke_ids.txt) (8 ids). For each
id, assert `workspace.patch` exists and the container exited.

```sh
while read -r id; do
  PYTHONPATH=. harbor run --dataset swebench-verified \
    --agent bench.agent:SymphonyAgent \
    --model anthropic/claude-sonnet-5 \
    --include-task-name "$id" \
    --n-concurrent 1
done < bench/smoke_ids.txt
```

## Memory extraction benchmark

`uv run python bench/memory.py --model openai:gpt-6-luna` runs a small labeled
set of synthetic transcripts through the actual capture queue and a live model.
It prints saved facts, expected versus observed capture, and timings. Storage is
temporary; provider calls require credentials and incur costs. Compare the same
model and cases across revisions. A single run is diagnostic, not a statistically
reliable accuracy or latency estimate. Inspect the facts as well as the score:
the benchmark checks whether any fact was saved, not semantic correctness.

## Provider benchmark

`run.py` measures Symphony's `core_ai` providers against openai-python,
anthropic-python, google-genai, LiteLLM and, optionally, the Vercel AI SDK. It
benchmarks whichever `core_ai` is importable, so check out another revision to
compare. Nothing in the repo is modified.

```sh
uv sync --all-packages
uv pip install -r bench/requirements.txt
uv run --no-sync python bench/run.py --mock --quick     # ~2 min, no network, no keys
uv run --no-sync python bench/run.py --mock --with-node # full mock matrix; `npm install` in bench/node first
OPENAI_API_KEY=... uv run --no-sync python bench/run.py --live --model gpt-4o-mini --budget-usd 0.05
```

- **Mock.** `mock_server.py` replays the streams in `fixtures.py` (OpenAI,
  Anthropic and Gemini SSE: 2,000 text deltas, a 150-chunk tool call and usage)
  over HTTP and TLS. The TLS certificate is generated into a temp dir for each
  run. Each client runs in its own process (`mock_worker.py`), which reports
  TTFE, total time, events/s, CPU per 1k tokens, 10 and 100 concurrent streams,
  peak RSS and new TCP connections counted by the server. `rttproxy.py` adds
  emulated round-trip time and `coldstart.py` measures imports.
- **Live.** `live.py` uses the OpenAI Responses API only. It reads
  `OPENAI_API_KEY` from the environment, never prints or stores it, and skips
  live mode when it is unset. Before every request it checks the worst-case
  cost against `--budget-usd` and stops instead of going over.
- **Output.** `bench/results/<UTC timestamp>/` (or `--out DIR`) gets
  `results.json`, `report.md` and `report.png`. `bench/results/` is ignored by git.

`core_ai/tests/test_bench_smoke.py` runs the Symphony clients against the
fixture streams in CI.

## Code Mode

Compare Monty with the former QuickJS implementation from PR #257. Run from the repository root on Linux using Python 3.11. The worktree supplies only the older coding agent. Both runs share the harness and interpreter environment.

```sh
git worktree add --detach ../quickjs 81638b08d6d02c4abbd33fe1212657e689ae0c06
uv sync --locked --all-packages --dev
uv pip install quickjs-ng==0.18.0.2
PYTHONPATH=../quickjs/coding_agent/src .venv/bin/python bench/codemode.py quickjs
.venv/bin/python bench/codemode.py monty
git worktree remove ../quickjs
```

Each row uses two warmups and 50 timed runs per engine with a new worker each time. The timer covers harness dispatch through worker shutdown. Each invocation must produce the expected value, tool count and a single transcript result. Reads use 16,000-byte local files and three parallel slots. No model, network, interactive approval or paid API calls are involved.

Linux, Python 3.11.18, Monty 1.7.0 and quickjs-ng 0.18.0.2. Times in milliseconds.

| Workload | QuickJS p50 | Monty p50 | QuickJS p95 | Monty p95 |
| --- | ---: | ---: | ---: | ---: |
| Constant expression | 43.76 | 5.04 | 69.10 | 13.99 |
| Sum 10,000 squares | 43.12 | 7.80 | 65.72 | 20.90 |
| One read | 45.84 | 7.12 | 71.46 | 17.49 |
| 12 serial reads | 58.71 | 26.35 | 90.71 | 48.39 |
| 12 parallel reads | 59.40 | 24.54 | 95.51 | 48.76 |

An extra untimed parallel run sampled child RSS after each nested read. The largest sample was 14.64 MiB for QuickJS and 13.04 MiB for Monty. This excludes the parent and can miss transient peaks. The old worker starts a Python interpreter to host QuickJS. These results include that overhead and vary with host load and filesystem caching. Fixed scripts measure execution, not model generation quality.

## Offline terminal responsiveness

Run `uv run python bench/tui_startup.py` from an editable workspace. It uses
a temporary home, a dummy key, no catalog network request and no model call.
The timer starts before importing the TUI in an already running interpreter.
The 110 × 32 Textual test driver measures the first post-refresh callback,
the first observation of a constructed agent and the largest interval between
5 ms heartbeat callbacks during initialization. First dispatch ends at the
presenter’s call to the view. It excludes terminal rendering and inference.
History read measures event loading and child lookup on 100 run markers
and 9,900 tool output events. It excludes transcript layout.

For paired runs, use the same interpreter and dependencies in both trees.
Set BASE to the absolute path of a clean base worktree.

```sh
for i in 1 2 3 4 5 6 7 8; do
  for root in "$BASE" "$PWD"; do
    echo "$root $i"
    PYTHONPATH="$root/coding_agent/src" .venv/bin/python bench/tui_startup.py
  done
done
```

Compare medians across fresh processes. CPU contention, filesystem caching
and scheduler jitter affect the samples. These are diagnostic values, not CI thresholds.
