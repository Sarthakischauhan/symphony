from __future__ import annotations

import concurrent.futures
import os
import stat
from pathlib import Path

import pytest
from coding_agent.web.assets import resolve_static


def _write_fake_npm(bin_dir: Path, log_path: Path) -> None:
    script = bin_dir / "npm"
    script.write_text(
        "#!/bin/sh\n"
        "set -e\n"
        f"echo \"$*\" >> {log_path}\n"
        "if [ \"$1\" = \"ci\" ]; then\n"
        "  mkdir -p node_modules/.bin\n"
        "  sleep 0.15\n"
        "  touch node_modules/.bin/vite\n"
        "  chmod +x node_modules/.bin/vite\n"
        "elif [ \"$1\" = \"run\" ] && [ \"$2\" = \"build\" ]; then\n"
        "  test -x node_modules/.bin/vite\n"
        "  mkdir -p dist\n"
        "  echo \"<html>ok</html>\" > dist/index.html\n"
        "fi\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)


@pytest.mark.e2e
def test_resolve_static_serializes_concurrent_builds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "web-ui"
    source.mkdir()
    (source / "package.json").write_text("{}", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_path = tmp_path / "npm.log"
    _write_fake_npm(bin_dir, log_path)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    packaged = tmp_path / "missing-packaged"

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(resolve_static, packaged, source) for _ in range(4)]
        results = [future.result() for future in futures]

    assert all(result == source / "dist" for result in results)
    assert (source / "dist" / "index.html").is_file()
    invocations = log_path.read_text(encoding="utf-8").splitlines()
    assert invocations == ["ci", "run build"]


@pytest.mark.e2e
def test_resolve_static_reuses_existing_dist_without_invoking_npm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "web-ui"
    (source / "dist").mkdir(parents=True)
    (source / "package.json").write_text("{}", encoding="utf-8")
    (source / "dist" / "index.html").write_text("<html>cached</html>", encoding="utf-8")
    monkeypatch.setenv("PATH", "")

    dist = resolve_static(tmp_path / "missing-packaged", source)
    assert dist == source / "dist"
