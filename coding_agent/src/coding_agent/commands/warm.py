"""Opt-in, workspace-scoped TUI reattachment using a private tmux server."""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
from pathlib import Path


def warm_command(workspace: Path, home: Path) -> list[str]:
    key = hashlib.sha256(os.fsencode(workspace.resolve()) + b"\0" + os.fsencode(home.resolve())).hexdigest()[:24]
    command = [sys.executable]
    if not vars(sys).get("frozen", False):
        command.extend(["-m", "coding_agent.cli"])
    return [
        "tmux", "-L", f"symphony-{key}", "-f", "/dev/null",
        "new-session", "-A", "-s", "symphony", "-c", str(workspace),
        "--", *command, "--workspace", str(workspace),
    ]


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(
        prog="symphony warm",
        description="Start or reattach the workspace TUI. Ctrl+b then d detaches. Quitting ends the session.",
    )
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    workspace = parser.parse_args(argv).workspace.expanduser().resolve()
    if not workspace.is_dir():
        parser.error(f"no such workspace: {workspace}")
    if not shutil.which("tmux"):
        parser.error("install tmux to use warm sessions, or run symphony directly")
    if os.getenv("TMUX"):
        parser.error("run symphony warm outside tmux, or run symphony inside your existing session")
    from coding_agent.config.paths import symphony_dir

    command = warm_command(workspace, symphony_dir())
    os.execvp(command[0], command)
