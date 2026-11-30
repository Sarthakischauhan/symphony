"""Boot benchmark: ``symphony --version``, ``--help`` and ready-for-input, via hyperfine.

Not a test; pytest does not collect it. CI runs it and uploads the JSON as an
artifact; no number fails a build.

    python coding_agent/benchmarks/boot_bench.py --out boot.json

Every command runs in a fresh, isolated environment: a temporary ``HOME``,
``SYMPHONY_HOME``, XDG directories and workspace, a dummy OpenAI key (no
request is ever sent) and no update check. Your ``~/.symphony`` and ``PATH``
are never read. ``--bin-dir`` picks the installation to measure; by default
it is the directory of the interpreter running this script.

Commands: ``symphony --version``, ``symphony --help``, ``ready-for-input``
(the TUI has painted and the prompt has focus) and ``agent-ready`` (the
agent is built too); see ``boot_ready_probe.py``.

Output: one JSON object keyed by command name, each with ``median_ms``,
``p95_ms``, ``mean_ms``, ``min_ms``, ``max_ms`` and ``n``.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

PROBE = Path(__file__).resolve().with_name("boot_ready_probe.py")
PROVIDER_KEYS = (
    "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "XAI_API_KEY", "GROK_API_KEY",
    "OPENROUTER_API_KEY", "AI_GATEWAY_API_KEY", "VERCEL_AI_GATEWAY_API_KEY",
)


def isolated_env(root: Path, bin_dir: Path) -> dict[str, str]:
    """A process environment that shares nothing with the caller's home."""
    env = {key: value for key, value in os.environ.items() if key not in PROVIDER_KEYS}
    home = root / "home"
    for name in ("symphony", ".cache", ".config", ".local/share"):
        (home / name).mkdir(parents=True, exist_ok=True)
    env.update(
        HOME=str(home),
        SYMPHONY_HOME=str(home / "symphony"),
        XDG_CACHE_HOME=str(home / ".cache"),
        XDG_CONFIG_HOME=str(home / ".config"),
        XDG_DATA_HOME=str(home / ".local/share"),
        PATH=os.pathsep.join([str(bin_dir), "/usr/bin", "/bin"]),
        PYTHONNOUSERSITE="1",
        OPENAI_API_KEY="sk-bench-not-real",
        SYMPHONY_NO_UPDATE_CHECK="1",
        TEXTUAL_ANIMATIONS="none",
        TERM="xterm-256color",
        COLORTERM="truecolor",
    )
    return env


def percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    rank = (len(ordered) - 1) * pct / 100
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def summary(times_s: list[float]) -> dict[str, float]:
    ms = [value * 1000 for value in times_s]
    return {
        "median_ms": statistics.median(ms),
        "p95_ms": percentile(ms, 95),
        "mean_ms": statistics.mean(ms),
        "min_ms": min(ms),
        "max_ms": max(ms),
        "n": len(ms),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bin-dir", type=Path, default=Path(sys.executable).parent)
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--out", type=Path, default=Path("boot-bench.json"))
    args = parser.parse_args()
    hyperfine = shutil.which("hyperfine")
    if hyperfine is None:
        raise SystemExit("hyperfine is not on PATH")
    bin_dir = args.bin_dir.resolve()
    with tempfile.TemporaryDirectory(prefix="symphony-boot-bench-") as tmp:
        root = Path(tmp)
        workspace = root / "workspace"
        workspace.mkdir()
        probe = f"{shlex.quote(str(bin_dir / 'python'))} {shlex.quote(str(PROBE))} {shlex.quote(str(workspace))}"
        commands = {
            "symphony --version": f"{shlex.quote(str(bin_dir / 'symphony'))} --version",
            "symphony --help": f"{shlex.quote(str(bin_dir / 'symphony'))} --help",
            "ready-for-input": probe + " input",
            "agent-ready": probe + " agent",
        }
        export = root / "hyperfine.json"
        command = [
            hyperfine, "--shell=none", "--style", "basic", "--runs", str(args.runs),
            "--warmup", str(args.warmup), "--export-json", str(export),
        ]
        for name, line in commands.items():
            command += ["--command-name", name, line]
        subprocess.run(command, check=True, cwd=workspace, env=isolated_env(root, bin_dir))
        results = json.loads(export.read_text())["results"]
    report = {result["command"]: summary(result["times"]) for result in results}
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    for name, row in report.items():
        print(f"{name:<20} median={row['median_ms']:8.1f} ms  p95={row['p95_ms']:8.1f} ms  n={row['n']}")


if __name__ == "__main__":
    main()
