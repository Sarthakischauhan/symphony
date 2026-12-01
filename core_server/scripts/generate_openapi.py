#!/usr/bin/env python3
"""Write core-server's OpenAPI document to ``core_server/openapi.json``.

This is a maintainer command, as in opencode's protocol package:

    uv run python core_server/scripts/generate_openapi.py          # rewrite it
    uv run python core_server/scripts/generate_openapi.py --check  # CI drift check

The document comes from ``create_app`` with the default in-process backend, so
it lists every route core-server registers, the RunControl ones included.
Commit the result whenever a route, a model, or the package version changes.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from core_ai.registry import ModelRegistry

from core_server import build_config, create_app

OUTPUT = Path(__file__).resolve().parents[1] / "openapi.json"


def render() -> str:
    """The OpenAPI document of a default ``create_app``, as committed: 2-space JSON plus a newline."""
    app = create_app(build_config(registry=ModelRegistry()))
    return json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    """Rewrite ``openapi.json``, or with ``--check`` return 1 when it differs from ``render()``."""
    document = render()
    if "--check" in argv:
        if not OUTPUT.exists() or OUTPUT.read_text(encoding="utf-8") != document:
            print(
                "core_server/openapi.json is stale. Run `uv run python core_server/scripts/generate_openapi.py`.",
                file=sys.stderr,
            )
            return 1
        return 0
    OUTPUT.write_text(document, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
