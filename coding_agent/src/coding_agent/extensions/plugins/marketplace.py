"""Marketplaces: reading a plugin catalog, and keeping the added ones.

Read from ``.agents/plugins/marketplace.json`` (Codex), ``.claude-plugin/marketplace.json``
or ``.cursor-plugin/marketplace.json``, in that order. A plugin's ``source`` is a
relative path (``./plugins/x``), ``{source: local, path}``, ``{source: github, repo}``,
``{source: url|git, url}`` or ``{source: git-subdir, url, path}``, each git form with
an optional ``ref`` and ``sha`` pin.

An added marketplace is a staged copy under ``<symphony home>/plugins/marketplaces/<name>/``,
so its relative plugin paths keep working and nothing is read from the original
location again until ``marketplace update``. Adding one fetches files only.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from coding_agent.extensions.plugins.manifest import PLUGIN_NAME
from coding_agent.extensions.plugins.state import MarketplaceRecord, load_state, plugins_dir, save_state
from coding_agent.extensions.source import GITHUB_BASE, Source, parse_source, stage

MARKETPLACE_PATHS = (
    ".agents/plugins/marketplace.json",
    ".claude-plugin/marketplace.json",
    ".cursor-plugin/marketplace.json",
)
MAX_MARKETPLACE_BYTES = 1_000_000


class SourceSpec(BaseModel):

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    source: Literal["local", "path", "github", "url", "git", "git-subdir"]
    path: str = ""
    repo: str = ""
    url: str = ""
    ref: str = ""
    sha: str = ""


class MarketplacePlugin(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(pattern=PLUGIN_NAME)
    source: str | SourceSpec
    description: str = ""
    version: str = ""


class MarketplaceManifest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(pattern=PLUGIN_NAME)
    plugins: list[MarketplacePlugin]

    def entry(self, name: str) -> MarketplacePlugin:
        for item in self.plugins:
            if item.name == name:
                return item
        raise ValueError(f"marketplace {self.name!r} has no plugin {name!r}; it lists: {', '.join(i.name for i in self.plugins) or 'nothing'}")


@dataclass(frozen=True)
class PluginOrigin:

    source: Source
    sha: str = ""


def read_marketplace(root: Path) -> MarketplaceManifest:
    errors: list[str] = []
    for relative in MARKETPLACE_PATHS:
        path = root / relative
        if not path.is_file():
            continue
        try:
            if path.stat().st_size > MAX_MARKETPLACE_BYTES:
                raise ValueError("marketplace file is too large")
            return MarketplaceManifest.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, UnicodeError, ValueError, ValidationError) as exc:
            errors.append(f"{relative}: {exc}")
    if errors:
        raise ValueError("; ".join(errors))
    raise ValueError("no marketplace file (looked for " + ", ".join(MARKETPLACE_PATHS) + ")")


def plugin_origin(entry: MarketplacePlugin, marketplace_root: Path) -> PluginOrigin:
    spec = entry.source
    if isinstance(spec, str):
        return PluginOrigin(_inside(marketplace_root, spec))
    if spec.source in {"local", "path"}:
        return PluginOrigin(_inside(marketplace_root, spec.path))
    if spec.source == "github":
        return PluginOrigin(Source("git", f"{GITHUB_BASE}{spec.repo}.git", spec.ref), spec.sha)
    if not spec.url:
        raise ValueError(f"plugin {entry.name!r}: source {spec.source!r} needs a url")
    subdir = spec.path if spec.source == "git-subdir" else ""
    return PluginOrigin(Source("git", spec.url, spec.ref, subdir), spec.sha)


def marketplace_root(name: str) -> Path:
    return plugins_dir() / "marketplaces" / name


def add_marketplace(text: str, *, cwd: Path) -> tuple[MarketplaceRecord, MarketplaceManifest]:
    source = parse_source(text, cwd=cwd, marketplaces=False)
    staged, manifest, revision, scratch = _fetch(source)
    with scratch:
        state = load_state()
        known = state.marketplaces.get(manifest.name)
        if known is not None and known.source != source:
            raise ValueError(f"a marketplace named {manifest.name!r} is already added from {known.source.describe()}; remove it first")
        _install(manifest.name, staged)
        record = MarketplaceRecord(name=manifest.name, source=source, revision=revision)
        state.marketplaces[manifest.name] = record
        save_state(state)
    return record, manifest


def list_marketplaces() -> list[tuple[MarketplaceRecord, MarketplaceManifest | None]]:
    listed: list[tuple[MarketplaceRecord, MarketplaceManifest | None]] = []
    for name, record in sorted(load_state().marketplaces.items()):
        try:
            listed.append((record, read_marketplace(marketplace_root(name))))
        except ValueError:
            listed.append((record, None))
    return listed


def update_marketplaces(name: str | None = None) -> list[tuple[str, str]]:
    state = load_state()
    if name is not None and name not in state.marketplaces:
        raise ValueError(f"no marketplace named {name!r}; see: symphony plugins marketplace list")
    outcomes: list[tuple[str, str]] = []
    for item in sorted(state.marketplaces.values(), key=lambda record: record.name):
        if name not in {None, item.name}:
            continue
        try:
            staged, manifest, revision, scratch = _fetch(item.source)
            with scratch:
                if manifest.name != item.name:
                    raise ValueError(f"the source now calls itself {manifest.name!r}")
                _install(item.name, staged)
            state.marketplaces[item.name] = item.model_copy(update={"revision": revision})
            outcomes.append((item.name, f"updated · {len(manifest.plugins)} plugins"))
        except ValueError as exc:
            outcomes.append((item.name, f"failed: {exc}"))
    save_state(state)
    return outcomes


def remove_marketplace(name: str) -> int:
    state = load_state()
    if state.marketplaces.pop(name, None) is None:
        raise ValueError(f"no marketplace named {name!r}; see: symphony plugins marketplace list")
    shutil.rmtree(marketplace_root(name), ignore_errors=True)
    save_state(state)
    return sum(1 for record in state.plugins.values() if record.marketplace == name)


def _inside(root: Path, relative: str) -> Source:
    path = Path(relative)
    if not relative or path.is_absolute() or ".." in path.parts:
        raise ValueError(f"plugin path {relative!r} must be relative and stay inside the marketplace")
    return Source("local", str(root), subdir=relative)


def _fetch(source: Source) -> tuple[Path, MarketplaceManifest, str, tempfile.TemporaryDirectory[str]]:
    plugins_dir().mkdir(parents=True, exist_ok=True)
    scratch = tempfile.TemporaryDirectory(dir=plugins_dir(), prefix=".staging-")
    try:
        staged = Path(scratch.name) / "marketplace"
        revision = stage(source, staged)
        return staged, read_marketplace(staged), revision, scratch
    except BaseException:
        scratch.cleanup()
        raise


def _install(name: str, staged: Path) -> None:
    target = marketplace_root(name)
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(staged), target)


__all__ = [
    "MARKETPLACE_PATHS", "MarketplaceManifest", "MarketplacePlugin", "PluginOrigin",
    "add_marketplace", "list_marketplaces", "marketplace_root", "plugin_origin",
    "read_marketplace", "remove_marketplace", "update_marketplaces",
]
