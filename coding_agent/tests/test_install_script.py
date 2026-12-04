"""The installer checks the tool it just installed, even off PATH."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "install.sh"


def _fake_uv(list_output: str) -> str:
    # The installer calls: tool dir --bin, tool list --show-extras, then tool install.
    return (
        "#!/bin/sh\n"
        'if [ "$1 $2 $3" = "tool dir --bin" ]; then\n'
        '  printf "%s\\n" "$TOOL_BIN"\n'
        'elif [ "$1 $2" = "tool list" ]; then\n'
        "  printf '%s\\n' '" + list_output + "'\n"
        'elif [ "$1 $2" = "tool install" ]; then\n'
        '  printf "%s\\n" "$*" >> "$LOG"\n'
        "else\n"
        '  printf "unexpected: %s\\n" "$*" >> "$LOG"\n'
        "  exit 1\n"
        "fi\n"
    )


def _run(
    tmp_path: Path, *args: str, env: dict[str, str] | None = None, list_output: str = ""
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tool_bin = tmp_path / "tool-bin"
    tool_bin.mkdir()
    log = tmp_path / "calls"
    uv = bin_dir / "uv"
    uv.write_text(_fake_uv(list_output), encoding="utf-8")
    uv.chmod(0o755)
    symphony = tool_bin / "symphony"
    symphony.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$LOG"\nexit 1\n', encoding="utf-8")
    symphony.chmod(0o755)
    full_env = {
        **os.environ,
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "TOOL_BIN": str(tool_bin),
        "LOG": str(log),
        "SYMPHONY_VERSION": "0.0.1",
    }
    # A real SYMPHONY_DIAGRAMS in the agent environment must not leak into these tests.
    full_env.pop("SYMPHONY_DIAGRAMS", None)
    if env:
        full_env.update(env)
    result = subprocess.run(["sh", str(SCRIPT), *args], env=full_env, text=True, capture_output=True, check=False)
    return result, log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def test_install_runs_doctor_off_path(tmp_path: Path) -> None:
    result, lines = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert lines == [
        "tool install --force --python >=3.11 symphony-code==0.0.1",
        "doctor --check --offline",
    ]
    assert "doctor found problems" in result.stdout


def test_diagrams_flag_installs_the_extra(tmp_path: Path) -> None:
    result, lines = _run(tmp_path, "--diagrams")
    assert result.returncode == 0, result.stderr
    assert lines[0] == "tool install --force --python >=3.11 symphony-code[diagrams]==0.0.1"


def test_diagrams_env_installs_the_extra(tmp_path: Path) -> None:
    result, lines = _run(tmp_path, env={"SYMPHONY_DIAGRAMS": "1"})
    assert result.returncode == 0, result.stderr
    assert lines[0] == "tool install --force --python >=3.11 symphony-code[diagrams]==0.0.1"


def test_re_run_keeps_an_already_installed_diagrams_extra(tmp_path: Path) -> None:
    result, lines = _run(tmp_path, list_output="symphony-code v0.0.1 [extras: diagrams]")
    assert result.returncode == 0, result.stderr
    assert lines[0] == "tool install --force --python >=3.11 symphony-code[diagrams]==0.0.1"
    assert "keeping the already-installed diagrams extra" in result.stdout


def test_re_run_without_the_extra_stays_plain(tmp_path: Path) -> None:
    result, lines = _run(tmp_path, list_output="symphony-code v0.0.1")
    assert result.returncode == 0, result.stderr
    assert lines[0] == "tool install --force --python >=3.11 symphony-code==0.0.1"
