"""The installer checks the tool it just installed, even off PATH."""

import os
import subprocess
from pathlib import Path


def test_install_runs_doctor_off_path(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tool_bin = tmp_path / "tool-bin"
    tool_bin.mkdir()
    log = tmp_path / "calls"
    uv = bin_dir / "uv"
    uv.write_text(
        '#!/bin/sh\n'
        'if [ "$1 $2 $3" = "tool dir --bin" ]; then\n'
        '  printf "%s\\n" "$TOOL_BIN"\n'
        'else\n'
        '  printf "install\\n" >> "$LOG"\n'
        'fi\n',
        encoding="utf-8",
    )
    uv.chmod(0o755)
    symphony = tool_bin / "symphony"
    symphony.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$LOG"\nexit 1\n', encoding="utf-8")
    symphony.chmod(0o755)
    script = Path(__file__).resolve().parents[2] / "install.sh"
    env = {**os.environ, "PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path),
           "TOOL_BIN": str(tool_bin), "LOG": str(log), "SYMPHONY_VERSION": "0.0.1"}
    result = subprocess.run(["sh", str(script)], env=env, text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
    assert log.read_text(encoding="utf-8").splitlines() == ["install", "doctor --check --offline"]
    assert "doctor found problems" in result.stdout
