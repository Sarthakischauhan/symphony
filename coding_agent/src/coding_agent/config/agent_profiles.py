"""Named, explicitly selected coding-agent profiles."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from coding_agent.config.paths import symphony_dir


@dataclass(frozen=True)
class AgentProfile:
    name: str
    model: str = ""
    instructions: str = ""
    tools: tuple[str, ...] | None = None
    plugins: tuple[str, ...] | None = None

    def allows(self, tool: str, plugin: str = "") -> bool:
        """``tools`` names single tools and ``plugins`` everything a plugin brings; leaving one out does not limit it."""
        if self.tools is not None and tool in self.tools:
            return True
        if plugin and self.plugins is not None:
            return plugin in self.plugins
        return self.tools is None


def load_agent_profile(workspace: str | Path, name: str) -> AgentProfile:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name):
        raise ValueError("invalid agent profile name")
    roots = (Path(workspace) / ".symphony" / "agents", symphony_dir() / "agents")
    path = next((p for root in roots for p in (root / f"{name}.yaml", root / f"{name}.yml") if p.is_file()), None)
    if path is None:
        raise ValueError(f"agent profile not found: {name}")
    import yaml

    try:
        if path.stat().st_size > 65536:
            raise ValueError("profile exceeds 64 KiB")
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError(f"cannot read agent profile {path}: {exc}") from exc
    if not isinstance(data, dict) or set(data) - {"name", "model", "instructions", "tools", "plugins"}:
        raise ValueError(f"invalid agent profile fields in {path}")
    if data.get("name", name) != name:
        raise ValueError(f"agent profile name must match filename: {path}")
    model, instructions = data.get("model", ""), data.get("instructions", "")
    if not isinstance(model, str) or not isinstance(instructions, str):
        raise ValueError(f"profile model and instructions must be strings: {path}")
    return AgentProfile(name, model.strip(), instructions.strip(), _names(data, "tools", path), _names(data, "plugins", path))


def _names(data: dict[str, Any], field: str, path: Path) -> tuple[str, ...] | None:
    value = data.get(field)
    if value is None:
        return None
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise ValueError(f"profile {field} must be a list of {field.removesuffix('s')} names: {path}")
    return tuple(value)
