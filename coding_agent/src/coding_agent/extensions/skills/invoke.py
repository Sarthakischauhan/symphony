from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from coding_agent.config.catalog import SlashCommand
from coding_agent.extensions.skills.catalog import effective_mode
from coding_agent.extensions.skills.models import Skill
from coding_agent.extensions.skills.registry import SkillRegistry

MAX_TRIGGERS = 6
_TOKEN = re.compile(r"/([A-Za-z0-9][A-Za-z0-9_-]*(?::[A-Za-z0-9][A-Za-z0-9_-]*)?)(?=\s|$)")


class _SkillHost(Protocol):
    skills: object
    config: object
    user_addons: object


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
    while len(found) < MAX_TRIGGERS:
        match = _TOKEN.match(body)
        if match is None:
            break
        name = match.group(1)
        skill = None if name.lower() in reserved else registry.get(name)
        if skill is None:
            break
        found.append(skill)
        body = body[match.end():].lstrip()
    return SkillTrigger(tuple(found), body) if found else None


def reserved_commands(agent: _SkillHost) -> frozenset[str]:
    from coding_agent.extensions.user_addons.surface import BUILTIN_COMMAND_NAMES

    addon = {item.name.lower() for item in agent.user_addons.surface.slash_commands}
    return BUILTIN_COMMAND_NAMES | addon


def _skills_config(agent: _SkillHost) -> object | None:
    try:
        agent_config = agent.config
        config = agent_config.skills if agent_config is not None else None
    except AttributeError:
        return None
    if config is None or not config.enabled:
        return None
    return config


def invocable_registry(agent: _SkillHost) -> SkillRegistry | None:
    try:
        skills = agent.skills
    except AttributeError:
        return None
    if isinstance(skills, SkillRegistry):
        registry = skills
    else:
        try:
            registry = skills.registry
        except AttributeError:
            registry = None
    config = _skills_config(agent)
    if not isinstance(registry, SkillRegistry) or config is None:
        return None
    disabled = frozenset(config.disabled)
    available = tuple(
        skill for skill in registry.skills
        if effective_mode(skill, config.settings, disabled) != "off"
    )
    return SkillRegistry(available)


def skill_slash_commands(agent: _SkillHost) -> tuple[SlashCommand, ...]:
    registry = invocable_registry(agent)
    if registry is None:
        return ()
    taken = reserved_commands(agent)
    return tuple(
        SlashCommand(skill.name, skill.description, "[request]")
        for skill in registry.skills
        if skill.name.lower() not in taken
    )


def prepare_turn(agent: _SkillHost, prompt: str) -> str:
    registry = invocable_registry(agent)
    if registry is None:
        return prompt
    trigger = parse_skill_trigger(prompt, registry, reserved=reserved_commands(agent))
    if trigger is None:
        return prompt
    lines = [
        "The user invoked these skills. Read each SKILL.md with read_file and follow it before acting.",
        *(f"- {skill.name} (file: {skill.path})" for skill in trigger.skills),
    ]
    return "\n".join(lines + ["", trigger.remainder]) if trigger.remainder else "\n".join(lines)


__all__ = [
    "MAX_TRIGGERS",
    "SkillTrigger",
    "parse_skill_trigger",
    "prepare_turn",
    "skill_slash_commands",
]
