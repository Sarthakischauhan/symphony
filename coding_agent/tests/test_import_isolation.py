"""Headless layers must not load the Textual TUI.

The stdio server, Symphony Web and the voice add-on run without a terminal UI
(Zeron hosts the server; the add-on is a harness hook), and the ``symphony``
entry point must reach them without importing the TUI first. Each check runs in a fresh
interpreter, because this test process has usually imported the TUI already.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

HEADLESS_MODULES = (
    "coding_agent.protocols.stdio.server",
    "coding_agent.protocols.stdio.commands",
    "coding_agent.web.server",
    "coding_agent.web.backend",
    "coding_agent.cli",
    "coding_agent.commands.themes_cli",
    "coding_agent.doctor",
    "coding_agent.addons.voice.addon",
    "coding_agent.addons.voice.speak",
    "coding_agent.addons.voice.stream",
)


def _loaded_after_import(module: str) -> list[str]:
    script = (
        "import importlib, sys\n"
        f"importlib.import_module({module!r})\n"
        "print(','.join(sorted(name for name in sys.modules\n"
        "    if name == 'textual' or name.startswith(('textual.', 'coding_agent.tui')))))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env=dict(os.environ),
        check=True,
    )
    return [name for name in done.stdout.strip().split(",") if name]


@pytest.mark.parametrize("module", HEADLESS_MODULES)
def test_headless_module_does_not_load_textual_or_the_tui(module: str) -> None:
    assert _loaded_after_import(module) == []


def test_stdio_server_and_voice_addon_together_leave_textual_unloaded() -> None:
    script = (
        "import sys\n"
        "import coding_agent.protocols.stdio.server, coding_agent.addons.voice.addon\n"
        "print('textual' in sys.modules)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60, check=True
    )
    assert done.stdout.strip() == "False"


@pytest.mark.parametrize("command", ["web", "stdio", "acp", "bench", "run", "doctor"])
def test_symphony_subcommands_do_not_load_textual_or_the_tui(command: str) -> None:
    # Parsing --help imports the subcommand's module and exits before any work.
    script = (
        "import sys\n"
        "from coding_agent.cli import main\n"
        f"sys.argv = ['symphony', {command!r}, '--help']\n"
        "try:\n"
        "    main()\n"
        "except SystemExit:\n"
        "    pass\n"
        "print(','.join(sorted(name for name in sys.modules\n"
        "    if name == 'textual' or name.startswith(('textual.', 'coding_agent.tui')))), file=sys.stderr)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60, check=True
    )
    assert done.stderr.strip() == ""


@pytest.mark.parametrize("flag", ["--version", "--help"])
def test_version_and_help_load_neither_textual_nor_the_agent(flag: str) -> None:
    script = (
        "import sys\n"
        "from coding_agent.cli import main\n"
        f"sys.argv = ['symphony', {flag!r}]\n"
        "main()\n"
        "print(','.join(sorted(name for name in sys.modules\n"
        "    if name in {'textual', 'core_ai', 'core_harness', 'coding_agent.agent', 'coding_agent.tui.app'}\n"
        "    or name.startswith('textual.'))), file=sys.stderr)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60, check=True
    )
    assert done.stdout.startswith("symphony " if flag == "--version" else "usage: symphony")
    assert done.stderr.strip() == ""


def test_version_matches_the_installed_distribution() -> None:
    from importlib.metadata import version

    from coding_agent.cli import dist_info_version

    assert dist_info_version() == version("symphony-code")


def test_importing_core_ai_loads_no_provider_or_http_client() -> None:
    script = (
        "import sys\n"
        "import core_ai, coding_agent\n"
        "print(','.join(sorted(name for name in sys.modules\n"
        "    if name in {'httpx', 'dotenv', 'coding_agent.agent'} or name.startswith('core_ai.providers.')\n"
        "    and name not in {'core_ai.providers.base', 'core_ai.providers.catalog'})))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60, check=True
    )
    assert done.stdout.strip() == ""


def test_old_import_paths_hand_back_the_moved_objects() -> None:
    from coding_agent.addons.voice import credentials
    from coding_agent.commands import catalog
    from coding_agent.tui.commands import catalog as old_catalog
    from coding_agent.tui.composer import voice as tui_voice

    assert old_catalog.SLASH_COMMANDS is catalog.SLASH_COMMANDS
    assert old_catalog.EFFORTS is catalog.EFFORTS
    assert old_catalog.command_matches is catalog.command_matches
    assert tui_voice.grok_voice_credentials is credentials.grok_voice_credentials
    assert tui_voice.UnavailableVoice is credentials.UnavailableVoice


# Loaded with the agent or on first use, never for the TUI's first paint.
AFTER_FIRST_PAINT = ("pydantic", "core_harness", "markdown_it", "pygments", "httpx")


def test_tui_first_paint_leaves_agent_dependencies_unloaded(tmp_path) -> None:
    script = (
        "import asyncio, sys\n"
        "from coding_agent.tui.app import CodingAgentApp\n"
        "CodingAgentApp._start_agent = lambda self: None\n"
        "async def main():\n"
        f"    app = CodingAgentApp(workspace={str(tmp_path)!r})\n"
        "    async with app.run_test() as pilot:\n"
        "        await pilot.pause()\n"
        "        assert app.query_one('#prompt').has_focus\n"
        f"        loaded = sorted(name for name in sys.modules if name.split('.')[0] in {AFTER_FIRST_PAINT!r})\n"
        "        print(','.join(loaded))\n"
        "asyncio.run(main())\n"
    )
    env = {**os.environ, "HOME": str(tmp_path), "SYMPHONY_HOME": str(tmp_path / "symphony")}
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60, env=env, check=True
    )
    assert done.stdout.strip() == ""
