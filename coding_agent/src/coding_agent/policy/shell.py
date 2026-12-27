"""Lightweight shell command splitter and hazard detector for bash policy evaluation."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ShellAnalysis:
    segments: tuple[str, ...]
    has_substitution: bool
    has_redirect: bool


def analyze_shell(command: str) -> ShellAnalysis:
    segments: list[str] = []
    current: list[str] = []
    in_single = False
    in_double = False
    has_substitution = False
    has_redirect = False
    i = 0
    n = len(command)

    while i < n:
        ch = command[i]
        nxt = command[i + 1] if i + 1 < n else ""

        if in_single:
            current.append(ch)
            if ch == "'":
                in_single = False
            i += 1
            continue

        if ch == "\\" and i + 1 < n:
            current.append(ch)
            current.append(nxt)
            i += 2
            continue

        if in_double:
            if ch == "$" and nxt == "(":
                has_substitution = True
            elif ch == "`":
                has_substitution = True
            elif ch == '"':
                in_double = False
            current.append(ch)
            i += 1
            continue

        if ch == "'":
            in_single = True
            current.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            current.append(ch)
            i += 1
            continue

        if ch == "`" or (ch in ("$", "<", ">") and nxt == "("):
            has_substitution = True
            current.append(ch)
            i += 1
            continue

        if ch in (";", "\n"):
            _flush(current, segments)
            i += 1
            continue
        if ch == "|" and nxt == "&":
            has_redirect = True
            _flush(current, segments)
            i += 2
            continue
        if ch in ("&", "|") and nxt == ch:
            _flush(current, segments)
            i += 2
            continue
        if ch in ("|", "&"):
            if ch == "&" and _is_fd_dup(command, i):
                current.append(ch)
                i += 1
                continue
            _flush(current, segments)
            i += 1
            continue

        if ch == "<":
            has_redirect = True
            current.append(ch)
            i += 1
            continue

        if ch == ">":
            if not _is_harmless_stderr_to_stdout(command, i):
                has_redirect = True
            current.append(ch)
            i += 1
            continue

        current.append(ch)
        i += 1

    _flush(current, segments)
    return ShellAnalysis(
        segments=tuple(segments),
        has_substitution=has_substitution,
        has_redirect=has_redirect,
    )


def _flush(buf: list[str], out: list[str]) -> None:
    text = "".join(buf).strip()
    buf.clear()
    if text:
        out.append(text)


def _is_fd_dup(command: str, amp_index: int) -> bool:
    return amp_index > 0 and command[amp_index - 1] == ">"


def _is_harmless_stderr_to_stdout(command: str, gt_index: int) -> bool:
    return (
        gt_index > 0
        and command[gt_index - 1] == "2"
        and command[gt_index : gt_index + 3] == ">&1"
    )
