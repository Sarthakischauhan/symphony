"""Read a plugin's manifest in any of the formats plugins ship in.

Looked up in Codex's order, first valid file wins: the portable Agent Plugins
``plugin.json`` at the root, then ``.codex-plugin``, ``.claude-plugin`` and
``.cursor-plugin``. Reading is parsing JSON; no plugin code is touched.

What Symphony can use from a plugin: its skills (``skills`` defaults to
``./skills/``) and, under ``extensions.symphony``, an addon directory. Anything
else the manifest or the plugin tree declares is reported as skipped with a
reason, never silently ignored and never pretended to work.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, field_validator

from coding_agent.extensions.skills.models import fold_whitespace

MANIFEST_PATHS = (
    "plugin.json",
    ".codex-plugin/plugin.json",
    ".claude-plugin/plugin.json",
    ".cursor-plugin/plugin.json",
)
MAX_MANIFEST_BYTES = 256_000
PLUGIN_NAME = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"
UNSUPPORTED: dict[str, str] = {
    "agents": "plugin-defined agents are not supported",
    "commands": "plugin slash commands are not supported",
    "hooks": "hooks are not supported; Symphony runs plugin code only as an addon",
    "automations": "automations are not supported",
    "mcpServers": "plugin MCP servers are not loaded; add them with symphony mcp add",
    "apps": "apps are not supported",
    "lspServers": "language servers are not supported",
    "outputStyles": "output styles are not supported",
}
_TREE_MARKERS = {
    "agents": "agents", "commands": "commands", "hooks": "hooks", "automations": "automations",
    "hooks.json": "hooks", ".mcp.json": "mcpServers", "mcp.json": "mcpServers", ".app.json": "apps",
}


class ToolShow(BaseModel):
    """How an app can show a call: which arguments say what it is about, and what its result counts."""

    model_config = ConfigDict(extra="ignore")

    label: str = ""
    kind: Literal["read", "search", "edit", "run", "other"] = "other"
    subject: tuple[str, ...] = ()
    body: str = ""
    old: str = ""
    new: str = ""
    counts: tuple[str, ...] = ()
    wants: str = ""


class ToolInfo(BaseModel):
    """What a plugin says about one of its tools.

    ``access`` is what a call does, for a host's permissions; left out, a host should assume
    the most. ``load`` "full" sends the model the whole definition; "listed" only a line.
    """

    model_config = ConfigDict(extra="ignore")

    access: Literal["", "none", "read", "write", "run"] = ""
    load: Literal["listed", "full"] = "listed"
    summary: Annotated[str, AfterValidator(fold_whitespace), Field(max_length=200)] = ""
    show: ToolShow = ToolShow()


class SymphonyExtension(BaseModel):

    model_config = ConfigDict(extra="forbid")

    addons: str = "addons"
    tools: dict[str, ToolInfo] = Field(default_factory=dict)

    @field_validator("addons")
    @classmethod
    def _inside_plugin(cls, value: str) -> str:
        path = Path(value)
        if not value or path.is_absolute() or ".." in path.parts:
            raise ValueError("addons must be a relative directory inside the plugin")
        return value


class PluginManifest(BaseModel):

    model_config = ConfigDict(extra="ignore")

    name: str = Field(pattern=PLUGIN_NAME)
    version: str = ""
    description: Annotated[str, AfterValidator(fold_whitespace), Field(max_length=1000)] = ""
    skills: tuple[str, ...] = ("./skills/",)
    extensions: dict[str, Any] = Field(default_factory=dict)

    @field_validator("skills", mode="before")
    @classmethod
    def _one_or_many(cls, value: Any) -> Any:
        return (value,) if isinstance(value, str) else value

    @field_validator("skills")
    @classmethod
    def _inside_plugin(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for item in value:
            path = Path(item)
            if not item or path.is_absolute() or ".." in path.parts:
                raise ValueError(f"skills path {item!r} must be relative and stay inside the plugin")
        return value

    @property
    def symphony(self) -> SymphonyExtension | None:
        raw = self.extensions.get("symphony")
        return None if raw is None else SymphonyExtension.model_validate(raw)


@dataclass(frozen=True)
class LoadedManifest:
    manifest: PluginManifest
    path: Path
    root: Path
    skipped: tuple[tuple[str, str], ...]

    @property
    def tools(self) -> dict[str, ToolInfo]:
        return self.manifest.symphony.tools if self.manifest.symphony else {}

    @property
    def addon_dir(self) -> Path | None:
        symphony = self.manifest.symphony
        if symphony is None or not (self.root / symphony.addons).is_dir():
            return None
        return (self.root / symphony.addons).resolve()


def _unsupported(root: Path, raw: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    found = {key for key in UNSUPPORTED if key in raw}
    found |= {label for marker, label in _TREE_MARKERS.items() if (root / marker).exists()}
    return tuple((label, UNSUPPORTED[label]) for label in UNSUPPORTED if label in found)


def read_manifest(root: Path) -> LoadedManifest:
    errors: list[str] = []
    for relative in MANIFEST_PATHS:
        path = root / relative
        if not path.is_file():
            continue
        try:
            if path.stat().st_size > MAX_MANIFEST_BYTES:
                raise ValueError("manifest is too large")
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("manifest must be a JSON object")
            manifest = PluginManifest.model_validate(raw)
            symphony = manifest.symphony
            needs_addons = symphony is not None and ("addons" in symphony.model_fields_set or not symphony.tools)
            if needs_addons and not (root / symphony.addons).is_dir():
                raise ValueError(f"extensions.symphony.addons {symphony.addons!r} is not a directory")
        except (OSError, UnicodeError, ValueError, ValidationError) as exc:
            errors.append(f"{relative}: {_reason(exc)}")
            continue
        return LoadedManifest(manifest, path, root, _unsupported(root, raw))
    if errors:
        raise ValueError("; ".join(errors))
    raise ValueError("no plugin manifest (looked for " + ", ".join(MANIFEST_PATHS) + ")")


def _reason(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(f"{'.'.join(str(part) for part in error['loc']) or 'manifest'}: {error['msg']}" for error in exc.errors())
    return str(exc)


__all__ = ["MANIFEST_PATHS", "UNSUPPORTED", "LoadedManifest", "PluginManifest", "SymphonyExtension", "ToolInfo", "ToolShow", "read_manifest"]
