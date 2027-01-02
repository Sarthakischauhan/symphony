"""The ``symphony`` command: route subcommands, else open the TUI.

Each subcommand is imported only when chosen, so ``web``, ``stdio``, ``acp``,
``bench``, ``run``, ``skills``, ``plugins``, ``mcp`` and ``themes`` skip the TUI on their normal paths.
``acp --setup`` loads the provider wizard in a separate terminal process.
``doctor`` loads the theme parser only when ``~/.symphony/theme.toml`` exists.
``--version`` and ``--help`` import neither Textual nor the agent.
"""

from __future__ import annotations

import importlib
import os
import sys
from typing import NamedTuple

DIST_INFO_PREFIX = "symphony_code-"
DIST_INFO_SUFFIX = ".dist-info"


class Subcommand(NamedTuple):
    name: str
    summary: str
    module: str


SUBCOMMANDS = (
    Subcommand("run", "run one task headless, with no human", "coding_agent.run.cli"),
    Subcommand("web", "open Symphony in your browser", "coding_agent.web.server"),
    Subcommand("doctor", "check the install and repair what can be repaired", "coding_agent.commands.doctor"),
    Subcommand("update", "update to the latest release", "coding_agent.commands.updates"),
    Subcommand("mcp", "add, list and sign in to MCP servers", "coding_agent.commands.mcp_cli"),
    Subcommand("skills", "add, list and manage skills", "coding_agent.commands.skills_cli"),
    Subcommand("plugins", "add, list and manage plugins", "coding_agent.commands.plugins_cli"),
    Subcommand("themes", "list color themes and choose one", "coding_agent.commands.themes_cli"),
    Subcommand("acp", "serve the Agent Client Protocol to an editor", "coding_agent.protocols.acp"),
    Subcommand("stdio", "serve the JSONL protocol to a host app", "coding_agent.protocols.stdio"),
    Subcommand("bench", "run a benchmark task and write its patch", "coding_agent.bench.cli"),
)


def subcommand_help() -> str:
    width = max(len(item.name) for item in SUBCOMMANDS)
    lines = [f"  {item.name:<{width}}  {item.summary}" for item in SUBCOMMANDS]
    return "\n".join(("commands:", *lines, "", "Run 'symphony COMMAND --help' for a command's options."))


def dist_info_version() -> str:
    for entry in sys.path:
        try:
            names = os.listdir(entry or ".")
        except OSError:
            continue
        for name in names:
            if name.startswith(DIST_INFO_PREFIX) and name.endswith(DIST_INFO_SUFFIX):
                return name[len(DIST_INFO_PREFIX):-len(DIST_INFO_SUFFIX)]
    return "unknown"


def main() -> None:
    command = sys.argv[1] if len(sys.argv) > 1 else None
    if command in {"--version", "-V"}:
        print(f"symphony {dist_info_version()}")
        return
    if command in {"--help", "-h"}:
        from coding_agent.tui.__main__ import build_parser

        build_parser().print_help()
        return
    from setproctitle import setproctitle

    setproctitle("symphony")
    from core_ai.env_files import load_checkout_env

    load_checkout_env()
    selected = next((item for item in SUBCOMMANDS if item.name == command), None)
    if selected is not None:
        raise SystemExit(importlib.import_module(selected.module).main(sys.argv[2:]))
    from coding_agent.tui.__main__ import main as tui_main

    tui_main()


if __name__ == "__main__":
    main()
