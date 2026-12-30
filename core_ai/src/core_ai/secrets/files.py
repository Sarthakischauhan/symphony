"""Atomic private file I/O and advisory OS file locks for credential storage."""

from __future__ import annotations

import contextlib
import os
import sys
import tempfile
from pathlib import Path
from typing import Iterator

DIR_MODE = 0o700
FILE_MODE = 0o600


def ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        with contextlib.suppress(OSError):
            path.chmod(DIR_MODE)


def atomic_write_private(path: Path, content: str | bytes) -> None:
    ensure_private_dir(path.parent)
    if path.is_symlink():
        raise OSError(f"Refusing to write secret through symlink: {path}")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        if os.name == "posix":
            with contextlib.suppress(OSError, AttributeError, NotImplementedError):
                os.fchmod(fd, FILE_MODE)
        raw = content.encode("utf-8") if isinstance(content, str) else content
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if fd >= 0:
            os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise


@contextlib.contextmanager
def file_lock(lock_path: Path) -> Iterator[None]:
    ensure_private_dir(lock_path.parent)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.__dict__.get("O_NOFOLLOW", 0), FILE_MODE)
    try:
        _lock_fd(fd, unlock=False)
        try:
            yield
        finally:
            _lock_fd(fd, unlock=True)
    finally:
        os.close(fd)


def _lock_fd(fd: int, *, unlock: bool) -> None:
    if os.name == "posix":
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN if unlock else fcntl.LOCK_EX)
    elif sys.platform == "win32":
        import msvcrt

        mode = msvcrt.LK_UNLCK if unlock else msvcrt.LK_LOCK
        with contextlib.suppress(OSError):
            msvcrt.locking(fd, mode, 1)
