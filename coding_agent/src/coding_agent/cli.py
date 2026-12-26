"""The ``symphony`` command: route subcommands, else open the TUI.

Each subcommand is imported only when chosen, so ``web``, ``stdio``, ``acp``,
``bench``, ``run``, ``skills``, ``plugins``, ``mcp`` and ``themes`` skip the TUI on their normal paths.
``acp --setup`` loads the provider wizard in a separate terminal process.
``doctor`` loads the theme parser only when ``~/.symphony/theme.toml`` exists.
``--version`` and ``--help`` import neither Textual nor the agent.
"""

from __future__ import annotations

import os
import sys

DIST_INFO_PREFIX = "symphony_code-"
DIST_INFO_SUFFIX = ".dist-info"


def dist_info_version() -> str:
    """symphony-code's version, read from its ``.dist-info`` folder name.

    ``importlib.metadata`` imports the ``email`` package to parse metadata
    files; that import alone costs more than the rest of ``--version``.
    """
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
    # Library imports no longer read .env; the command loads the same file
    # importing a provider used to (core_ai/.env in a checkout).
    from core_ai.env_files import load_checkout_env

    load_checkout_env()
    if sys.argv[1:] in (["browser", "install"], ["browser", "check"]):
        from coding_agent.browser_setup import setup_browser

        setup_browser(sys.argv[2] == "install")
        return
    if command == "update":
        from coding_agent.updates import update_main

        raise SystemExit(update_main(sys.argv[2:]))
    if command == "doctor":
        from coding_agent.doctor import main as doctor_main

        raise SystemExit(doctor_main(sys.argv[2:]))
    if command == "web":
        from coding_agent.web.server import main as web_main

        raise SystemExit(web_main(sys.argv[2:]))
    if command == "stdio":
        from coding_agent.protocols.stdio import main as stdio_main

        raise SystemExit(stdio_main(sys.argv[2:]))
    if command == "acp":
        from coding_agent.protocols.acp import main as acp_main

        raise SystemExit(acp_main(sys.argv[2:]))
    if command == "bench":
        from coding_agent.bench.cli import main as bench_main

        raise SystemExit(bench_main(sys.argv[2:]))
    if command == "run":
        from coding_agent.run.cli import main as run_main

        raise SystemExit(run_main(sys.argv[2:]))
    if command == "skills":
        from coding_agent.commands.skills_cli import main as skills_main

        raise SystemExit(skills_main(sys.argv[2:]))
    if command == "plugins":
        from coding_agent.commands.plugins_cli import main as plugins_main

        raise SystemExit(plugins_main(sys.argv[2:]))
    if command == "mcp":
        from coding_agent.commands.mcp_cli import main as mcp_main

        raise SystemExit(mcp_main(sys.argv[2:]))
    if command == "themes":
        from coding_agent.commands.themes_cli import main as themes_main

        raise SystemExit(themes_main(sys.argv[2:]))
    from coding_agent.tui.__main__ import main as tui_main

    tui_main()


if __name__ == "__main__":
    main()
