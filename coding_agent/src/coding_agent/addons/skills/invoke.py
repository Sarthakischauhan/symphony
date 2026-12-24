from __future__ import annotations

import re
from dataclasses import dataclass

from coding_agent.addons.skills.models import Skill
from coding_agent.addons.skills.registry import SkillRegistry

MAX_TRIGGERS = 6
_TOKEN = re.compile(r"/([A-Za-z0-9][A-Za-z0-9_-]*(?::[A-Za-z0-9][A-Za-z0-9_-]*)?)")


@dataclass(frozen=True)
class SkillTrigger:
    skills: tuple[Skill, ...]
    remainder: str


def parse_skill_trigger(
    text: str,
    registry: SkillRegistry,
    *,
    reserved: frozenset[str] = frozenset(),
) -> SkillTrigger | None:
    body = text.lstrip()
    found: list[Skill] = []
    while body.startswith("/") and len(found) < MAX_TRIGGERS:
        match = _TOKEN.match(body)
        if match is None:
            break
        name = match.group(1)
        if name.lower() in reserved:
            break
        skill = registry.get(name)
        if skill is None:
            break
        rest = body[match.end():]
        if rest and not rest[0].isspace():
            break
        found.append(skill)
        body = rest.lstrip() if rest.startswith(" ") else rest
    if not found:
        return None
    return SkillTrigger(tuple(found), body)


def skill_commands(skills: tuple[Skill, ...], *, reserved: frozenset[str] = frozenset()) -> tuple[Skill, ...]:
    return tuple(skill for skill in skills if skill.name.lower() not in reserved)


def forced_skill_prompt(trigger: SkillTrigger) -> str:
    lines = [
        "The user invoked these skills. Read each SKILL.md with read_file and follow it before acting.",
        "The skill body is the instruction for this turn; do not skip it because the catalog already lists the skill.",
    ]
    for skill in trigger.skills:
        lines.append(f"- {skill.name} (file: {skill.path})")
    if trigger.remainder:
        lines.extend(["", trigger.remainder])
    return "\n".join(lines)


__all__ = ["MAX_TRIGGERS", "SkillTrigger", "forced_skill_prompt", "parse_skill_trigger", "skill_commands"]
