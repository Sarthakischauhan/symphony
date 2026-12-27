import multiprocessing
import os
import runpy
import sys
from pathlib import Path

multiprocessing.freeze_support()
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache" / "ms-playwright"))

if sys.argv[1:2] == ["update"]:
    sys.exit("Update this standalone installation from the Symphony GitHub Releases page.")

if sys.argv[1:3] == ["-m", "core_ai.models.discovery"]:
    del sys.argv[1:3]
    runpy.run_module("core_ai.models.discovery", run_name="__main__")
    sys.exit(0)

if sys.argv[1:3] == ["-m", "coding_agent.cli"]:
    del sys.argv[1:3]

from coding_agent.cli import main  # noqa: E402

main()
