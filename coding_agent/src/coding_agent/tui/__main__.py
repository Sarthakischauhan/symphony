"""python -m coding_agent.tui

Only argparse loads at import, so ``symphony --help`` and argument errors
never import Textual or the agent.
"""

from __future__ import annotations

import argparse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Symphony coding agent TUI")
    parser.add_argument(
        "--workspace",
        default=None,
        help="Working directory for relative paths and bash cwd (default: .)",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Model id (default: SYMPHONY_MODEL, OPENAI_MODEL, or first available provider)",
    )
    parser.add_argument("--profile", default=None, help="Named agent profile in .symphony/agents")
    parser.add_argument(
        "--resume",
        action="store_true",
        help="List saved sessions and interactively resume one",
    )
    parser.add_argument(
        "--continue",
        dest="continue_run",
        action="store_true",
        help="With --resume: continue the most recent session unattended if it was interrupted mid-run",
    )
    learning = parser.add_mutually_exclusive_group()
    learning.add_argument(
        "--learn",
        dest="enable_learning",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    learning.add_argument(
        "--no-learning",
        dest="enable_learning",
        action="store_false",
        help="Disable post-run learning / reflection",
    )
    parser.add_argument(
        "--unattended",
        action="store_true",
        help="No human in the loop: auto-approve (deny rules still apply) and auto-answer ask_user",
    )
    parser.add_argument(
        "--server",
        default=None,
        metavar="URL",
        help="Attach to a running `symphony web` (http://127.0.0.1:<port>/#<token>) instead of running the agent here",
    )
    parser.set_defaults(enable_learning=None)
    return parser


def main() -> None:
    """Run the terminal UI. Subcommands are routed by :mod:`coding_agent.cli`."""
    parser = build_parser()
    args = parser.parse_args()
    from coding_agent.updates import run_startup_update_check

    if run_startup_update_check(unattended=args.unattended) == "updated":
        return
    from pathlib import Path

    workspace = Path(args.workspace or ".").resolve()
    if args.server is not None:
        from coding_agent.tui.remote import parse_server_url

        for flag, used in (("--resume", args.resume), ("--profile", args.profile), ("--unattended", args.unattended)):
            if used:
                parser.error(f"{flag} is not supported with --server yet")
        try:
            server = parse_server_url(args.server)
        except ValueError as exc:
            parser.error(str(exc))
        from coding_agent.tui.app import run_tui

        run_tui(workspace=workspace, model_id=args.model, server=server)
        return
    if args.continue_run:
        if not args.resume:
            parser.error("--continue requires --resume")
        if args.profile:
            parser.error("--profile is not supported with --continue")
        from coding_agent.run.cli import continue_interrupted

        raise SystemExit(continue_interrupted(workspace, model=args.model))
    session_id = None
    if args.resume:
        import asyncio

        from coding_agent.addons.persistence.jsonl import JsonlPersistence, sessions_dir
        from coding_agent.tui.startup import ResumeApp, load_session_options
        from coding_agent.tui.stderr_guard import run_guarded

        persistence = JsonlPersistence(sessions_dir(client="tui"))
        sessions = asyncio.run(load_session_options(persistence))
        if not sessions:
            parser.error("no saved sessions found")
        session_id = run_guarded(ResumeApp(sessions))
        if session_id is None:
            return
        saved_workspace = persistence.session_workspace(session_id)
        if saved_workspace:
            workspace = Path(saved_workspace).resolve()
            if not workspace.is_dir():
                parser.error(f"session workspace no longer exists: {workspace}")
    from coding_agent.tui.app import run_tui

    run_tui(
        workspace=workspace,
        model_id=args.model,
        session_id=session_id,
        enable_learning=args.enable_learning,
        unattended=args.unattended,
        profile_name=args.profile,
    )


if __name__ == "__main__":
    # `python -m coding_agent.tui <subcommand>` still routes like `symphony`.
    from coding_agent.cli import main as cli_main

    cli_main()
