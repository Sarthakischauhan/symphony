"""python -m core_server"""

from __future__ import annotations

import argparse
from typing import Sequence

import uvicorn
from dotenv import load_dotenv

from core_server.app import PACKAGE_VERSION, create_app
from core_server.config import build_config


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="core-server", description="Symphony core-server")
    parser.add_argument("--version", action="version", version=f"%(prog)s {PACKAGE_VERSION}")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--model", default=None, help="Model id (default: OPENAI_MODEL)")
    parser.add_argument(
        "--system-prompt",
        default=None,
        help="Override the default system prompt",
    )
    parser.add_argument(
        "--cors",
        action="append",
        default=[],
        metavar="ORIGIN",
        help="Allowed CORS origin (repeat for multiple origins; default: none)",
    )
    args = parser.parse_args(argv)
    if "*" in args.cors:
        parser.error(
            "--cors '*' would let any website start runs, and core-server has no authentication; "
            "pass each allowed origin instead"
        )
    load_dotenv(override=True)
    kwargs = {}
    if args.system_prompt is not None:
        kwargs["system_prompt"] = args.system_prompt
    config = build_config(model_id=args.model, cors_origins=args.cors, **kwargs)
    uvicorn.run(create_app(config), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
