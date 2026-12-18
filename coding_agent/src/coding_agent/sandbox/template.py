from __future__ import annotations

import argparse
import os
from collections.abc import Sequence

from e2b import Template, default_build_logger

from coding_agent.config.config import SandboxConfig

PACKAGES = ["git", "curl", "ca-certificates", "ripgrep", "build-essential", "pkg-config", "jq", "unzip"]
NODE_SETUP = "curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && apt-get install -y nodejs"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m coding_agent.sandbox.template", description="Build the E2B template Symphony sessions run in"
    )
    parser.add_argument("--name", default=os.environ.get("SYMPHONY_E2B_TEMPLATE") or SandboxConfig().template)
    parser.add_argument("--cpu", type=int, default=2)
    parser.add_argument("--memory-mb", type=int, default=4096)
    args = parser.parse_args(argv)
    template = (
        Template()
        .from_python_image("3.12")
        .apt_install(PACKAGES)
        .run_cmd(NODE_SETUP, user="root")
        .run_cmd("pip install --no-cache-dir uv", user="root")
        .set_user("user")
        .set_workdir("/home/user")
    )
    built = Template.build(
        template, args.name, cpu_count=args.cpu, memory_mb=args.memory_mb, on_build_logs=default_build_logger()
    )
    print(f"Built {built.name}; set SYMPHONY_E2B_TEMPLATE={built.name} if it is not the configured template")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
