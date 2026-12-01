"""The core-server command line."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from core_server import PACKAGE_VERSION, ServerConfig, build_config
from core_server.__main__ import main as cli_main
from test_server import FakeRegistry


def test_cli_version_prints_the_package_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exited:
        cli_main(["--version"])
    assert exited.value.code == 0
    assert capsys.readouterr().out == f"core-server {PACKAGE_VERSION}\n"


def test_cli_cors_flags_allow_only_the_named_origins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.chdir(tmp_path)  # no stray .env
    served: dict[str, Any] = {}

    def capture(app: Any, *, host: str, port: int) -> None:
        served.update(app=app, host=host, port=port)

    monkeypatch.setattr("core_server.__main__.uvicorn.run", capture)
    monkeypatch.setattr("core_server.__main__.build_config", _cli_config)
    cli_main(["--cors", "http://localhost:3000", "--cors", "http://127.0.0.1:3000"])
    assert served["host"] == "127.0.0.1"
    allowed = preflight_on(served["app"], "http://localhost:3000")
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert preflight_on(served["app"], "http://127.0.0.1:3000").status_code == 200
    assert preflight_on(served["app"], "http://evil.example").status_code == 400

    cli_main([])
    assert preflight_on(served["app"], "http://localhost:3000").status_code == 400


def _cli_config(**kwargs: Any) -> ServerConfig:
    return build_config(registry=FakeRegistry(), **kwargs)


def preflight_on(app: Any, origin: str) -> httpx.Response:
    return TestClient(app).options(
        "/runs",
        headers={"Origin": origin, "Access-Control-Request-Method": "POST"},
    )


def test_cli_rejects_a_wildcard_cors_origin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def never_serve(app: Any, *, host: str, port: int) -> None:
        raise AssertionError("core-server must not start with --cors '*'")

    monkeypatch.setattr("core_server.__main__.uvicorn.run", never_serve)
    monkeypatch.setattr("core_server.__main__.build_config", _cli_config)
    with pytest.raises(SystemExit) as exited:
        cli_main(["--cors", "http://localhost:3000", "--cors", "*"])
    assert exited.value.code == 2
    assert "--cors '*'" in capsys.readouterr().err
