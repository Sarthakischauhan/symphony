"""What a skill is: its front matter, its typed arguments, and the validated record.

Skill files come from user directories and are pasted into the prompt, so the YAML
is untrusted. It is size-capped, loaded without aliases, and reduced to the keys the
catalog reads: name, description, args and invocation. One argument shape and one
renderer keep the prompt and /extensions in agreement.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

ArgType = Literal["string", "number", "boolean", "enum"]
_DEFAULT_TYPES = {"string": (str,), "number": (int, float), "boolean": (bool,), "enum": (str,)}
Invocation = Literal["auto", "manual"]
SkillMode = Literal["on", "name-only", "manual", "off"]
CATALOG_DESCRIPTION_CHARS = 160
SKILL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---[ \t]*(?:\n|\Z)", re.S)
_MAX_FRONT_MATTER_BYTES = 4096


def fold_whitespace(text: str) -> str:
    return " ".join(text.split())


Description = Annotated[str, AfterValidator(fold_whitespace), Field(min_length=1, max_length=1000)]


class ExtensionArg(BaseModel):

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    type: ArgType
    description: Description
    required: bool = False
    default: str | int | float | bool | None = None
    options: tuple[str, ...] = Field(default=(), alias="enum")

    @model_validator(mode="after")
    def _check_enum_and_default(self) -> ExtensionArg:
        if (self.type == "enum") != bool(self.options) or len(self.options) == 1 or "" in self.options:
            raise ValueError(f"argument {self.name}: type enum needs two or more options; other types take none")
        if len(set(self.options)) != len(self.options):
            raise ValueError(f"argument {self.name} has duplicate enum options")
        if self.default is None:
            return self
        if self.required:
            raise ValueError(f"argument {self.name} is required and cannot have a default")
        if type(self.default) not in _DEFAULT_TYPES[self.type]:
            raise ValueError(f"argument {self.name} default does not match type {self.type}")
        if self.options and self.default not in self.options:
            raise ValueError(f"argument {self.name} default is not in its enum")
        return self


def _unique_names(args: tuple[ExtensionArg, ...]) -> tuple[ExtensionArg, ...]:
    if len({arg.name for arg in args}) != len(args):
        raise ValueError("duplicate argument name")
    return args


ExtensionArgs = Annotated[tuple[ExtensionArg, ...], AfterValidator(_unique_names)]


def render_args(args: tuple[ExtensionArg, ...]) -> str:
    return ", ".join(
        f"{arg.name}: {arg.type}"
        + (f"[{'|'.join(arg.options)}]" if arg.options else "")
        + (
            f"={str(arg.default).lower() if isinstance(arg.default, bool) else arg.default}"
            if arg.default not in (None, "")
            else ""
        )
        + (" required" if arg.required else "")
        for arg in args
    )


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


__all__ = [
    "ArgType", "CATALOG_DESCRIPTION_CHARS", "Description", "ExtensionArg", "ExtensionArgs", "Invocation",
    "SKILL_NAME", "Skill", "SkillMode", "SkillSource", "fold_whitespace", "read_front_matter", "render_args",
]
