"""``symphony --help`` lists every command, and every listed command resolves."""

from __future__ import annotations

import importlib

import pytest

from coding_agent import cli


def test_help_lists_every_command_with_its_summary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli.sys, "argv", ["symphony", "--help"])
    cli.main()
    lines = [line.split(maxsplit=1) for line in capsys.readouterr().out.splitlines()]
    for item in cli.SUBCOMMANDS:
        assert [item.name, item.summary] in lines


@pytest.mark.parametrize("item", cli.SUBCOMMANDS, ids=lambda item: item.name)
def test_every_listed_command_routes_to_its_main(item: cli.Subcommand, monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[list[str]] = []
    monkeypatch.setattr(importlib.import_module(item.module), "main", lambda argv: received.append(argv) or 0)
    monkeypatch.setattr("setproctitle.setproctitle", lambda _title: None)
    monkeypatch.setattr(cli.sys, "argv", ["symphony", item.name, "--flag"])
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    assert exit_info.value.code == 0
    assert received == [["--flag"]]
