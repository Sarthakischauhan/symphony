"""Validated metadata for local skills."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from coding_agent.addons.skills.args import ExtensionArg

Invocation = Literal["auto", "manual"]
SkillMode = Literal["on", "name-only", "manual", "off"]
CATALOG_DESCRIPTION_CHARS = 160


@dataclass(frozen=True)
class SkillSource:

    origin: str
    path: Path
    namespace: str = ""


@dataclass(frozen=True)
class Skill:

    name: str
    description: str
    path: Path
    origin: str
    invocation: Invocation = "auto"
    args: tuple[ExtensionArg, ...] = ()

    @property
    def root(self) -> Path:
        return self.path.parent


__all__ = ["CATALOG_DESCRIPTION_CHARS", "Invocation", "Skill", "SkillMode", "SkillSource"]
