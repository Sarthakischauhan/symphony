"""Docs stay true: local links resolve, and the settings reference lists every key."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from coding_agent.config.config import CodingAgentConfig
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
REPOSITORY_LINK = re.compile(r"https://github\.com/Sarthakischauhan/symphony/(?:blob|tree)/main/")
RUNTIME_ONLY_SETTINGS = {"unattended"}


def _documents() -> list[Path]:
    listed = subprocess.run(["git", "ls-files", "*.md"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [ROOT / name for name in listed.splitlines() if "/fixtures/" not in name]


def _without_code_blocks(text: str) -> str:
    return re.sub(r"^```.*?^```", "", text, flags=re.MULTILINE | re.DOTALL)


def _anchors(path: Path) -> set[str]:
    text = _without_code_blocks(path.read_text(encoding="utf-8"))
    seen: dict[str, int] = {}
    anchors = set(re.findall(r'\b(?:id|name)="([^"]+)"', text))
    for heading in re.findall(r"^#{1,6} (.+)$", text, flags=re.MULTILINE):
        title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading.strip()).lower()
        slug = re.sub(r"[^\w\- ]", "", title).replace(" ", "-")
        repeat = seen.get(slug, 0)
        seen[slug] = repeat + 1
        anchors.add(f"{slug}-{repeat}" if repeat else slug)
    return anchors


def _setting_keys(model: type[BaseModel], prefix: str = "") -> Iterator[str]:
    for name, field in model.model_fields.items():
        annotation = field.annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            yield from _setting_keys(annotation, f"{prefix}{name}.")
        else:
            yield f"{prefix}{name}"


@pytest.mark.e2e
def test_local_doc_links_and_anchors_resolve() -> None:
    broken: list[str] = []
    for document in _documents():
        for link in re.findall(r"\]\(([^)\s]+)\)", _without_code_blocks(document.read_text(encoding="utf-8"))):
            local, in_repository = REPOSITORY_LINK.subn("", link)
            if not in_repository and re.match(r"[a-z][a-z0-9+.-]*:|/", link):
                continue
            name, _, anchor = local.partition("#")
            base = ROOT if in_repository else document.parent
            target = base / name if name else document
            missing_anchor = anchor and target.suffix == ".md" and target.exists() and anchor not in _anchors(target)
            if not target.exists() or missing_anchor:
                broken.append(f"{document.relative_to(ROOT)}: {link}")
    assert not broken, "Broken documentation links:\n" + "\n".join(broken)


@pytest.mark.e2e
def test_settings_reference_lists_exactly_the_real_keys() -> None:
    reference = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")
    section = reference.split("\n## Settings\n", 1)[1].split("\n## ", 1)[0]
    keys = set(_setting_keys(CodingAgentConfig)) - RUNTIME_ONLY_SETTINGS
    groups = {key.split(".")[0] for key in keys if "." in key}
    rows = [line.split("|")[1] for line in section.splitlines() if line.startswith("| `")]
    unused = section.split("### Accepted but unused", 1)[1]
    documented = {
        key for text in (*rows, unused) for key in re.findall(r"`([a-z_.]+)`", text)
        if key in keys or key.split(".")[0] in groups
    }
    assert documented == keys
