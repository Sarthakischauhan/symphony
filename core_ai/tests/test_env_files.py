"""Which .env a command loads, found the way the provider modules' import-time call found it."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from core_ai import env_files


def test_checkout_env_is_the_nearest_file_above_the_provider_modules(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    providers = tmp_path / "core_ai" / "src" / "core_ai" / "providers"
    providers.mkdir(parents=True)
    (tmp_path / ".env").write_text("A=root\n")
    (tmp_path / "core_ai" / ".env").write_text("A=core_ai\n")
    monkeypatch.setattr(env_files, "PROVIDERS_DIR", providers)
    assert env_files.checkout_env_file() == tmp_path / "core_ai" / ".env"


def test_load_checkout_env_overrides_the_process_like_the_old_import(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("ENV_FILES_TEST=file\n")
    monkeypatch.setattr(env_files, "checkout_env_file", lambda: path)
    monkeypatch.setenv("ENV_FILES_TEST", "process")
    assert env_files.load_checkout_env() == path
    assert os.environ["ENV_FILES_TEST"] == "file"


def test_no_checkout_env_loads_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(env_files, "checkout_env_file", lambda: None)
    assert env_files.load_checkout_env() is None


def test_symphony_env_file_follows_symphony_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SYMPHONY_HOME", str(tmp_path / "home"))
    assert env_files.symphony_env_file() == tmp_path / "home" / ".env"
    monkeypatch.delenv("SYMPHONY_HOME")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert env_files.symphony_env_file() == tmp_path / ".symphony" / ".env"
