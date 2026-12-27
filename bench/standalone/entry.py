"""Frozen CLI entry point, including Symphony's three Python child commands."""

import multiprocessing
import runpy
import sys


def launch() -> None:
    multiprocessing.freeze_support()
    if sys.argv[1:2] == ["-m"]:
        allowed = {"coding_agent.cli", "core_ai.models.discovery", "playwright"}
        if len(sys.argv) < 3 or sys.argv[2] not in allowed:
            raise SystemExit("Unsupported Symphony child module")
        module = sys.argv[2]
        sys.argv = sys.argv[2:]
        runpy.run_module(module, run_name="__main__", alter_sys=True)
        return
    from coding_agent.cli import main

    main()


if __name__ == "__main__":
    launch()
