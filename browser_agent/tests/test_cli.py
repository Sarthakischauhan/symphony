"""CLI guards: URL scheme and a required chat model. No browser is launched."""

from __future__ import annotations

import os

import pytest

from browser_agent.run.cli import main


def test_non_http_url_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["Read it.", "--url", "ftp://example.test/file"]) == 2
    assert "http" in capsys.readouterr().err


def test_missing_credentials_exit_before_the_browser(capsys: pytest.CaptureFixture[str], tmp_path) -> None:
    trace = tmp_path / "trace.json"
    argv = ["Search for travel and report the price.", "--url", "https://books.example/", "--trace", str(trace)]
    assert main(argv) == 2
    out, err = capsys.readouterr()
    assert "API_KEY" in err
    assert out == ""
    assert not trace.exists()


def test_main_loads_the_checkout_env_then_the_symphony_home_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    checkout = tmp_path / "checkout.env"
    checkout.write_text("BROWSER_ENV_CHECKOUT=checkout\nBROWSER_ENV_SHARED=checkout\n")
    home = tmp_path / "home"
    home.mkdir()
    (home / ".env").write_text("BROWSER_ENV_HOME=home\nBROWSER_ENV_SHARED=home\nBROWSER_ENV_PROCESS=home\n")
    monkeypatch.setattr("core_ai.env_files.checkout_env_file", lambda: checkout)
    monkeypatch.setenv("SYMPHONY_HOME", str(home))
    monkeypatch.setenv("BROWSER_ENV_PROCESS", "process")
    for name in ("BROWSER_ENV_CHECKOUT", "BROWSER_ENV_SHARED", "BROWSER_ENV_HOME"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit):
        main(["--help"])

    assert os.environ["BROWSER_ENV_CHECKOUT"] == "checkout"
    assert os.environ["BROWSER_ENV_SHARED"] == "checkout"
    assert os.environ["BROWSER_ENV_HOME"] == "home"
    assert os.environ["BROWSER_ENV_PROCESS"] == "process"
    for name in ("BROWSER_ENV_CHECKOUT", "BROWSER_ENV_SHARED", "BROWSER_ENV_HOME"):
        monkeypatch.delenv(name, raising=False)
