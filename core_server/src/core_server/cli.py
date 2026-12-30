from __future__ import annotations

import argparse
from typing import Sequence

import uvicorn
from dotenv import load_dotenv

from core_server.app import PACKAGE_VERSION, create_app
from core_server.config import build_config
from core_server.runs.backend import RunExecutor
from core_server.runs.durable import DurableRunBackend
from core_server.runs.sqlite import SQLiteRunStorage


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="core-server", description="Symphony core-server")
    parser.add_argument("--version", action="version", version=f"%(prog)s {PACKAGE_VERSION}")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--model", default=None, help="Model id (default: OPENAI_MODEL)")
    parser.add_argument("--system-prompt", default=None, help="Override the default system prompt")
    parser.add_argument("--cors", action="append", default=[], metavar="ORIGIN",
                        help="Allowed CORS origin (repeat for multiple origins; default: none)")
    parser.add_argument("--database", default=None, metavar="PATH",
                        help="Store runs in this SQLite file and continue unfinished ones after a restart")
    args = parser.parse_args(argv)
    if "*" in args.cors:
        parser.error("--cors '*' would let any website start runs, and core-server has no authentication; "
                     "pass each allowed origin instead")
    load_dotenv(override=True)
    prompt = {} if args.system_prompt is None else {"system_prompt": args.system_prompt}
    config = build_config(model_id=args.model, cors_origins=args.cors, **prompt)
    backend = DurableRunBackend(RunExecutor(config), SQLiteRunStorage(args.database)) if args.database else None
    uvicorn.run(create_app(config, run_backend=backend), host=args.host, port=args.port)
