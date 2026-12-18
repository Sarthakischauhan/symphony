from __future__ import annotations

import argparse
import os
import secrets
import stat
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

DEFAULT_TOKEN_FILE = Path("~/.config/symphony/token")
MIN_TOKEN_CHARS = 32


class TokenError(RuntimeError):
    pass


def write_token(path: Path) -> str:
    token = secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=".token-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            handle.write(token + "\n")
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise
    return token


def read_token(path: Path) -> str:
    try:
        with path.open("rb") as handle:
            if stat.S_IMODE(os.fstat(handle.fileno()).st_mode) & 0o077:
                raise TokenError(f"{path} can be read by other users; run: chmod 600 {path}")
            token = handle.read(4096).decode("ascii").strip()
    except OSError as exc:
        raise TokenError(f"cannot read {path} ({exc.strerror}); create it with: symphony web token new") from exc
    except UnicodeError as exc:
        raise TokenError(f"{path} does not hold a token") from exc
    if len(token) < MIN_TOKEN_CHARS:
        raise TokenError(f"{path} holds a token shorter than {MIN_TOKEN_CHARS} characters")
    return token


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="symphony web token", description="Manage the server-mode access token")
    actions = parser.add_subparsers(dest="action", required=True)
    new = actions.add_parser("new", help="Write a fresh token, replacing the old one, and print it once")
    new.add_argument("--token-file", type=Path, default=DEFAULT_TOKEN_FILE)
    args = parser.parse_args(argv)
    path = args.token_file.expanduser()
    token = write_token(path)
    print(f"Wrote {path}. Enter this token in the app; it is not shown again:", file=sys.stderr, flush=True)
    print(token, flush=True)
    return 0
