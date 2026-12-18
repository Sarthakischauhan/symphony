from __future__ import annotations

import asyncio
import json
import sys
from typing import Any, Dict, Mapping, TextIO

Frame = Dict[str, Any]


class FrameDecodeError(ValueError):
    pass


class InvalidJsonError(FrameDecodeError):
    pass


class NonObjectFrameError(FrameDecodeError):
    pass


def write_json_line(payload: Mapping[str, Any], *, stream: TextIO | None = None) -> None:
    target = sys.__stdout__ if stream is None else stream
    target.write(json.dumps(payload, default=str, ensure_ascii=False) + "\n")
    target.flush()


def parse_json_line(line: str) -> Frame:
    try:
        data = json.loads(line)
    except json.JSONDecodeError as exc:
        raise InvalidJsonError("invalid JSON") from exc
    if not isinstance(data, dict):
        raise NonObjectFrameError("frame must be an object")
    return data


async def read_stdin_line(stream: TextIO | None = None) -> str:
    source = sys.stdin if stream is None else stream
    return await asyncio.to_thread(source.readline)


def redirect_stdout_to_stderr() -> None:
    sys.stdout = sys.stderr
