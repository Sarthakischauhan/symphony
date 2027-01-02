from __future__ import annotations

import subprocess

import pytest
from coding_agent.system import open_url as browser


class FakePopen:
    calls: list[tuple[list[str], dict[str, object]]] = []

    def __init__(self, argv: list[str], **kwargs: object) -> None:
        self.calls.append((argv, kwargs))


@pytest.fixture
def popen(monkeypatch: pytest.MonkeyPatch) -> type[FakePopen]:
    FakePopen.calls = []
    monkeypatch.setattr(browser.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(browser.shutil, "which", lambda name: f"/usr/bin/{name}" if name else None)
    monkeypatch.setattr(browser.webbrowser, "open", lambda url: pytest.fail("the stdlib opener keeps the tty"))
    return FakePopen


@pytest.mark.parametrize(("platform", "opener"), [("darwin", "open"), ("linux", "xdg-open")])
def test_opener_gets_no_terminal_streams(popen: type[FakePopen], monkeypatch: pytest.MonkeyPatch, platform: str, opener: str) -> None:
    monkeypatch.setattr(browser.sys, "platform", platform)
    assert browser.open_url("https://example.com/login") is True
    [(argv, kwargs)] = popen.calls
    assert argv == [f"/usr/bin/{opener}", "https://example.com/login"]
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL


def test_other_schemes_are_refused(popen: type[FakePopen]) -> None:
    assert browser.open_url("-a Calculator") is False
    assert browser.open_url("javascript:alert(1)") is False
    assert popen.calls == []


def test_failure_to_start_the_opener_is_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError("no such opener")

    monkeypatch.setattr(browser.sys, "platform", "darwin")
    monkeypatch.setattr(browser.shutil, "which", lambda name: "/usr/bin/open")
    monkeypatch.setattr(browser.subprocess, "Popen", refuse)
    assert browser.open_url("https://example.com") is False


def test_without_a_known_opener_the_stdlib_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(browser.sys, "platform", "win32")
    monkeypatch.setattr(browser.shutil, "which", lambda name: None)
    monkeypatch.setattr(browser.webbrowser, "open", lambda url: opened.append(url) or True)
    assert browser.open_url("https://example.com") is True
    assert opened == ["https://example.com"]
