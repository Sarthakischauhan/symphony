"""Check the installed coding agent against the published PyPI release.

The check runs before the TUI starts. It compares the installed
``symphony-code`` version with the latest version published on PyPI. A
matching version continues silently. A newer release asks before installing,
unless ``updates.auto`` is true in ``~/.symphony/config.json``.

Only a uv tool install of the PyPI release is ever replaced. A run from a
source checkout, a local (``file://``) install, editable or not, and any
install ``uv tool list`` does not show as this PyPI tool are left alone:
rewriting a developer's build is not an update.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import Callable, Mapping

PACKAGE = "symphony-code"
PYPI_URL = f"https://pypi.org/pypi/{PACKAGE}/json"
TIMEOUT_SECONDS = 3.0
SOURCE_ROOT = Path(__file__).resolve().parents[3]

Prompt = Callable[[str, str], bool]


@dataclass(frozen=True)
class UpdateDecision:

    action: str
    current: str | None = None
    latest: str | None = None
    message: str = ""


def installed_version() -> str | None:
    if (SOURCE_ROOT / ".git").exists():
        return None
    try:
        dist = distribution(PACKAGE)
    except PackageNotFoundError:
        return None
    direct = dist.read_text("direct_url.json")
    if direct:
        try:
            origin = json.loads(direct)
        except json.JSONDecodeError:
            return None
        url = origin.get("url") if isinstance(origin, dict) else None
        if not isinstance(url, str) or url.startswith("file:"):
            return None
    value = dist.version
    if not value or value == "0.0.0":
        return None
    return value


def pypi_tool_install() -> bool:
    command = ["uv", "tool", "list", "--show-version-specifiers", "--show-paths"]
    try:
        listed = subprocess.run(command, check=False, text=True, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    if listed.returncode != 0:
        return False
    for line in listed.stdout.splitlines():
        if not line.startswith(f"{PACKAGE} v"):
            continue
        required = line.partition(" [required: ")[2].partition("]")[0]
        environment = line.rpartition(" (")[2].removesuffix(")")
        return "://" not in required and Path(environment).resolve() == Path(sys.prefix).resolve()
    return False


def latest_version(
    opener: Callable[..., object] | None = None,
    *,
    timeout: float = TIMEOUT_SECONDS,
) -> str | None:
    request = urllib.request.Request(PYPI_URL, headers={"Accept": "application/json"})
    if opener is None:
        from coding_agent.tls import https_context

        def opener(request: urllib.request.Request, *, timeout: float) -> object:
            return urllib.request.urlopen(request, timeout=timeout, context=https_context())

    try:
        with opener(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeError, ValueError):
        return None
    info = payload.get("info") if isinstance(payload, dict) else None
    latest = info.get("version") if isinstance(info, dict) else None
    return latest if isinstance(latest, str) and latest else None


def is_newer(latest: str, current: str) -> bool:
    return _release(latest) > _release(current)


def _release(value: str) -> tuple[int, ...]:
    numbers = value.split("+", 1)[0].split(".", 3)
    parsed: list[int] = []
    for number in numbers:
        digits = ""
        for character in number:
            if not character.isdigit():
                break
            digits += character
        parsed.append(int(digits or "0"))
    return tuple(parsed)


def check_for_update(
    *,
    current: str | None,
    latest: str | None,
    auto: bool,
    enabled: bool = True,
) -> UpdateDecision:
    if not enabled or current is None or latest is None or not is_newer(latest, current):
        return UpdateDecision("continue", current, latest)
    if auto:
        return UpdateDecision(
            "update",
            current,
            latest,
            f"Updating symphony-code {current} to {latest}.",
        )
    return UpdateDecision(
        "ask",
        current,
        latest,
        f"symphony-code {latest} is available (installed: {current}). Update now? [y/N] ",
    )


def apply_update(target: str) -> subprocess.CompletedProcess[str]:
    if not target or any(character.isspace() for character in target):
        raise ValueError(f"invalid release version: {target!r}")
    command = ["uv", "tool", "install", "--upgrade", f"{PACKAGE}=={target}"]
    return subprocess.run(command, check=False, text=True, capture_output=True)


def update_main(argv: list[str] | None = None) -> int:
    import argparse

    argparse.ArgumentParser(description="Update the installed Symphony uv tool from PyPI").parse_args(argv)
    current = installed_version()
    if current is None or not pypi_tool_install():
        print("Cannot update: this is not a PyPI symphony-code uv tool install.")
        return 1
    latest = latest_version()
    if latest is None:
        print("Cannot update: could not determine the latest PyPI release.")
        return 1
    if not is_newer(latest, current):
        print(f"symphony-code {current} is already up to date.")
        return 0
    decision = startup_update_check(
        {"updates": {"auto": True}}, current=lambda: current, latest=lambda: latest,
        enabled=True, pypi_install=lambda: True,
    )
    return 0 if decision.action == "updated" else 1


def _screen_prompt(current: str, latest: str) -> bool:
    from coding_agent.tui.screens.update import ask_to_update

    return ask_to_update(current, latest)


def run_startup_update_check(*, unattended: bool = False) -> str:
    from coding_agent.config.config import ensure_spawn_settings
    from coding_agent.config.paths import symphony_dir

    config = ensure_spawn_settings(symphony_dir())
    if unattended and not config.updates.auto:
        return "continue"
    return startup_update_check({"updates": config.updates.model_dump()}).action


def startup_update_check(
    config: Mapping[str, object],
    *,
    current: Callable[[], str | None] = installed_version,
    latest: Callable[[], str | None] = latest_version,
    prompt: Prompt | None = None,
    install: Callable[[str], subprocess.CompletedProcess[str]] | None = None,
    output: Callable[[str], None] = print,
    enabled: bool | None = None,
    pypi_install: Callable[[], bool] = pypi_tool_install,
) -> UpdateDecision:
    settings = config.get("updates") if isinstance(config.get("updates"), Mapping) else {}
    if enabled is None:
        enabled = os.environ.get("SYMPHONY_NO_UPDATE_CHECK", "").strip().lower() not in {"1", "true", "yes"}
    enabled = enabled and settings.get("enabled", True) is not False
    current_version = current() if enabled else None
    decision = check_for_update(
        current=current_version,
        latest=latest() if enabled and current_version is not None else None,
        auto=bool(settings.get("auto")),
        enabled=enabled,
    )
    if decision.action == "continue":
        return decision
    target = decision.latest
    if target is None:
        return UpdateDecision("continue", decision.current)
    if not pypi_install():
        return UpdateDecision("continue", decision.current, decision.latest)
    accepted = decision.action == "update"
    if decision.action == "ask":
        ask = prompt or _screen_prompt
        try:
            accepted = bool(ask(decision.current or "", target))
        except EOFError:
            accepted = False
        if not accepted:
            output(f"Continuing with symphony-code {decision.current}.")
            return UpdateDecision("continue", decision.current, decision.latest)
    else:
        output(decision.message)
    result = (install or apply_update)(target)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        output(f"Update to {decision.latest} failed; continuing with {decision.current}.")
        if detail:
            output(detail)
        return UpdateDecision("failed", decision.current, decision.latest, detail)
    output(f"Updated symphony-code to {decision.latest}. Running `symphony doctor --check --offline`.")
    try:
        doctor = subprocess.run(
            [str(Path(sys.prefix) / "bin" / "symphony"), "doctor", "--check", "--offline"],
            check=False,
            text=True,
            capture_output=True,
        )
        if doctor.returncode:
            output("Doctor found problems; run `symphony doctor` for details.")
            detail = "\n".join(part.strip() for part in (doctor.stdout, doctor.stderr) if part and part.strip())
            if detail:
                output(detail)
    except OSError as exc:
        output(f"Could not run doctor: {exc}. Run `symphony doctor` manually.")
    output("Restart `symphony` to use the updated version.")
    return UpdateDecision("updated", decision.current, decision.latest)
