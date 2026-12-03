"""Exercise Vercel's ignored-build command against real git histories."""

import json
import os
import subprocess
from pathlib import Path


def test_ignore_command_compares_last_successful_deployment(tmp_path: Path) -> None:
    config = json.loads((Path(__file__).parent / "vercel.json").read_text(encoding="utf-8"))
    root = tmp_path / "repo"
    site = root / "site"
    site.mkdir(parents=True)

    def git(*args: str) -> str:
        result = subprocess.run(["git", *args], cwd=root, text=True, capture_output=True, check=True)
        return result.stdout.strip()

    def commit(message: str) -> str:
        git("add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", message)
        return git("rev-parse", "HEAD")

    def should_ignore(previous: str) -> int:
        env = {**os.environ, "VERCEL_GIT_PREVIOUS_SHA": previous}
        return subprocess.run(config["ignoreCommand"], shell=True, cwd=site, env=env, check=False).returncode

    git("init", "-q")
    (site / "page").write_text("initial", encoding="utf-8")
    initial = commit("initial")
    (root / "other").write_text("one", encoding="utf-8")
    unrelated = commit("unrelated")
    assert should_ignore(initial) == 0
    assert should_ignore("") != 0
    assert should_ignore("missing-commit") != 0
    (site / "page").write_text("changed", encoding="utf-8")
    commit("site change")
    (root / "other").write_text("two", encoding="utf-8")
    commit("another unrelated change")
    assert should_ignore(unrelated) != 0
    assert should_ignore(initial) != 0
