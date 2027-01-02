"""The skill catalog: one prompt block listing each skill's name, description and SKILL.md path.

The body of a skill is never in the prompt. The model reads the file at the
listed path with its ordinary read tool when a skill matches the task.

The block is a pure function of the skill set and its settings: skills are sorted
by name and the budget trims by a fixed rule, so the prompt prefix changes only
when the set (or a setting) does, and prompt caching survives restarts.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Mapping

from coding_agent.extensions.diagnostics import Diagnostic
from coding_agent.extensions.skills.models import CATALOG_DESCRIPTION_CHARS, Skill, SkillMode
from core_harness import estimate_text_tokens

CATALOG_HEADER = "Skills (when a skill matches the task, read its SKILL.md at the path shown before acting on that task):"
EntryState = Literal["full", "name-only", "manual", "off", "omitted"]


@dataclass(frozen=True)
class CatalogEntry:

    skill: Skill
    state: EntryState
    line: str = ""

    @property
    def tokens(self) -> int:
        return estimate_text_tokens(self.line + "\n") if self.line else 0


@dataclass(frozen=True)
class SkillCatalog:

    entries: tuple[CatalogEntry, ...] = ()
    text: str = ""
    tokens: int = 0
    notices: tuple[Diagnostic, ...] = ()


def _line(skill: Skill, state: EntryState) -> str:
    if state == "name-only":
        return f"- {skill.name} (file: {skill.path})"
    description = skill.description
    if len(description) > CATALOG_DESCRIPTION_CHARS:
        description = description[: CATALOG_DESCRIPTION_CHARS - 1].rstrip() + "…"
    return f"- {skill.name}: {description} (file: {skill.path})"


def effective_mode(skill: Skill, settings: Mapping[str, SkillMode], disabled: frozenset[str]) -> SkillMode:
    if skill.name in disabled:
        return "off"
    return settings.get(skill.name) or ("manual" if skill.invocation == "manual" else "on")


def build_catalog(
    skills: tuple[Skill, ...],
    *,
    settings: Mapping[str, SkillMode],
    disabled: frozenset[str] = frozenset(),
    max_tokens: int,
) -> SkillCatalog:
    states: dict[str, EntryState] = {}
    for skill in skills:
        mode = effective_mode(skill, settings, disabled)
        states[skill.name] = "full" if mode == "on" else mode
    ordered = sorted(skills, key=lambda skill: skill.name)
    listed = [skill for skill in ordered if states[skill.name] in {"full", "name-only"}]
    header = estimate_text_tokens(CATALOG_HEADER + "\n")

    def cost() -> int:
        return header + sum(estimate_text_tokens(_line(skill, states[skill.name]) + "\n") for skill in listed)

    notices: list[Diagnostic] = []
    trimmed = sorted(
        (skill for skill in listed if states[skill.name] == "full"),
        key=lambda skill: (-len(_line(skill, "full")), skill.name),
    )
    for skill in trimmed:
        if cost() <= max_tokens:
            break
        states[skill.name] = "name-only"
        notices.append(Diagnostic(skill.name, f"description left out to fit the {max_tokens} token skill catalog budget", "notice"))
    while listed and cost() > max_tokens:
        skill = listed.pop()
        states[skill.name] = "omitted"
        notices.append(Diagnostic(skill.name, f"left out of the skill catalog: over the {max_tokens} token budget", "notice"))
    entries = tuple(
        CatalogEntry(skill, states[skill.name], _line(skill, states[skill.name]) if states[skill.name] in {"full", "name-only"} else "")
        for skill in ordered
    )
    lines = [entry.line for entry in entries if entry.line]
    text = "\n".join([CATALOG_HEADER, *lines]) if lines else ""
    return SkillCatalog(entries, text, cost() if lines else 0, tuple(notices))


__all__ = ["CATALOG_HEADER", "CatalogEntry", "SkillCatalog", "build_catalog", "effective_mode"]
