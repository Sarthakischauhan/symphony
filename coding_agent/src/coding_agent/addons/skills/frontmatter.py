"""Split and validate the YAML front matter at the top of a SKILL.md.

Why: skill files come from user directories and are pasted into the prompt,
so the YAML is untrusted. It is size-capped, loaded without aliases, and
reduced to the keys the catalog reads: name, description, args and invocation.
"""

from __future__ import annotations

import re
from functools import lru_cache

from pydantic import BaseModel, ConfigDict, Field

from coding_agent.addons.skills.args import Description, ExtensionArgs
from coding_agent.addons.skills.models import Invocation

SKILL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---[ \t]*(?:\n|\Z)", re.S)
_MAX_FRONT_MATTER_BYTES = 4096


@lru_cache(maxsize=1)
def _no_alias_loader():
    import yaml

    class _NoAliasLoader(yaml.SafeLoader):

        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise ValueError("YAML aliases are not allowed in front matter")
            return super().compose_node(parent, index)

    return _NoAliasLoader


class _SkillFrontMatter(BaseModel):

    model_config = ConfigDict(extra="ignore")

    name: str = Field(pattern=SKILL_NAME.pattern, max_length=1000)
    description: Description
    args: ExtensionArgs = ()
    invocation: Invocation = "auto"


def read_front_matter(text: str) -> _SkillFrontMatter:
    import yaml

    match = _FRONT_MATTER.match(text)
    if match is None:
        raise ValueError("SKILL.md must start with a closed YAML front matter block")
    if len(match.group(1).encode()) > _MAX_FRONT_MATTER_BYTES:
        raise ValueError(f"front matter exceeds the {_MAX_FRONT_MATTER_BYTES} byte limit")
    try:
        data = yaml.load(match.group(1), Loader=_no_alias_loader())
    except (yaml.YAMLError, RecursionError) as exc:
        raise ValueError(f"invalid YAML front matter: {exc}") from exc
    return _SkillFrontMatter.model_validate(data)


__all__ = ["SKILL_NAME", "read_front_matter"]
