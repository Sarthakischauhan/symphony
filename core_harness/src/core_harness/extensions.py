"""User addons: folders whose ``setup(api)`` registers tools, slash commands and event handlers.

Each folder ``<root>/<name>/`` holds ``addon.toml`` or a bare ``addon.py``.
``load_addons`` imports each one under a unique module name and freezes what
it registered into an ``ExtensionSnapshot``. A failing addon is skipped with an
``AddonFailure``; loading never raises. The harness knows no product paths:
callers pass the roots.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
import tomllib
import uuid
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path, PurePath
from types import ModuleType
from typing import Any, Awaitable, Callable, Collection, Iterable, Mapping, Optional, Protocol, Union

from core_harness.types import ControlPlaneEventType, Tool, event_name

logger = logging.getLogger(__name__)

MANIFEST_NAME = "addon.toml"
DEFAULT_ENTRY = "addon.py"
DEFAULT_FACTORY = "setup"

AddonEvent = ControlPlaneEventType
ADDON_EVENTS: frozenset[str] = frozenset(event.value for event in ControlPlaneEventType)
EventPayload = Mapping[str, Any]
EventHandler = Callable[[str, EventPayload], None]
CommandHandler = Callable[[str], Union[str, Awaitable[str]]]
ToolSpec = Tool


@dataclass(frozen=True)
class CommandSpec:
    """A slash command. ``handler`` gets the text after ``/name`` and returns the reply."""

    name: str
    description: str
    handler: CommandHandler
    argument: str = ""


class ExtensionAPI(Protocol):
    """What an addon's ``setup(api)`` receives."""

    def register_tool(self, tool: Tool) -> None: ...

    def register_command(self, command: CommandSpec) -> None: ...

    def on(self, event: Union[str, AddonEvent], handler: EventHandler) -> Callable[[], None]:
        """Subscribe to one control-plane event. Returns an unsubscribe."""
        ...

    def register_ui_component(self, name: str, spec: Mapping[str, Any], *, description: str = "",
                              props: Optional[Mapping[str, str]] = None) -> None:
        """A named interface component: a json-render template the host expands into its own parts."""
        ...


@dataclass(frozen=True)
class UiComponentSpec:
    """A component an addon registered; the host decides which parts its template may use."""

    name: str
    spec: Mapping[str, Any]
    description: str = ""
    props: Mapping[str, str] = field(default_factory=dict)


@dataclass(eq=False)
class Subscription:
    event: str
    handler: EventHandler
    active: bool = True

    def cancel(self) -> None:
        self.active = False


@dataclass(frozen=True)
class LoadedAddon:
    name: str
    version: str
    root: Path
    tools: tuple[Tool, ...] = ()
    commands: tuple[CommandSpec, ...] = ()
    subscriptions: tuple[Subscription, ...] = ()
    ui_components: tuple[UiComponentSpec, ...] = ()
    dispose: Optional[Callable[[], object]] = None


@dataclass(frozen=True)
class AddonFailure:
    """Why an addon was skipped or failed. ``phase``: manifest, import, setup, register, hook or dispose."""

    name: str
    phase: str
    error: str


@dataclass(frozen=True)
class ExtensionSnapshot:
    loaded: tuple[LoadedAddon, ...] = ()
    failed: tuple[AddonFailure, ...] = ()
    notices: tuple[str, ...] = field(default=())

    @property
    def tools(self) -> tuple[Tool, ...]:
        return tuple(tool for addon in self.loaded for tool in addon.tools)

    @property
    def commands(self) -> tuple[CommandSpec, ...]:
        return tuple(command for addon in self.loaded for command in addon.commands)

    @property
    def tool_names(self) -> frozenset[str]:
        return frozenset(tool.name for tool in self.tools)

    @property
    def ui_components(self) -> tuple[UiComponentSpec, ...]:
        return tuple(component for addon in self.loaded for component in addon.ui_components)

    @cached_property
    def _subscriptions_by_event(self) -> dict[str, list[tuple[str, Subscription]]]:
        by_event: dict[str, list[tuple[str, Subscription]]] = {}
        for addon in self.loaded:
            for subscription in addon.subscriptions:
                by_event.setdefault(subscription.event, []).append((addon.name, subscription))
        return by_event


EMPTY_SNAPSHOT = ExtensionSnapshot()


@dataclass(frozen=True)
class AddonManifest:
    name: str
    version: str
    root: Path
    entry: Path
    factory: str


class AddonRecorder:
    """The ``ExtensionAPI`` one addon's ``setup`` writes into."""

    def __init__(self) -> None:
        self.tools: list[Tool] = []
        self.commands: list[CommandSpec] = []
        self.subscriptions: list[Subscription] = []
        self.ui_components: list[UiComponentSpec] = []

    def register_tool(self, tool: Tool) -> None:
        if not isinstance(tool, Tool) or not tool.name:
            raise TypeError("register_tool needs a named core_harness Tool")
        if any(existing.name == tool.name for existing in self.tools):
            raise ValueError(f"duplicate tool name: {tool.name!r}")
        self.tools.append(tool)

    def register_command(self, command: CommandSpec) -> None:
        if not isinstance(command, CommandSpec) or not command.name or not callable(command.handler):
            raise TypeError("register_command needs a CommandSpec with a callable handler")
        if any(existing.name == command.name for existing in self.commands):
            raise ValueError(f"duplicate command name: {command.name!r}")
        self.commands.append(command)

    def on(self, event: Union[str, AddonEvent], handler: EventHandler) -> Callable[[], None]:
        name = event_name(event)
        if name not in ADDON_EVENTS:
            raise ValueError(f"unknown event: {name!r}")
        if not callable(handler):
            raise TypeError("event handler must be callable")
        subscription = Subscription(name, handler)
        self.subscriptions.append(subscription)
        return subscription.cancel

    def register_ui_component(self, name: str, spec: Mapping[str, Any], *, description: str = "",
                              props: Optional[Mapping[str, str]] = None) -> None:
        if not isinstance(name, str) or not name:
            raise TypeError("register_ui_component needs a name")
        if not isinstance(spec, Mapping) or not isinstance(spec.get("elements"), Mapping) or spec.get("root") not in spec["elements"]:
            raise TypeError("register_ui_component needs a spec with root and elements")
        if any(existing.name == name for existing in self.ui_components):
            raise ValueError(f"duplicate ui component name: {name!r}")
        self.ui_components.append(UiComponentSpec(name, dict(spec), description, dict(props or {})))


def confined_entry(root: Path, entry: str) -> Path:
    """Resolve ``entry`` inside ``root``: no absolute paths, ``..``, or symlinks that leave it."""
    relative = PurePath(entry)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"entry {entry!r} must be a relative path inside the addon")
    path = (root.resolve() / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"entry {entry!r} escapes the addon folder")
    if not path.is_file():
        raise ValueError(f"entry {entry!r} is not a file")
    return path


def read_manifest(folder: Path) -> AddonManifest:
    data: dict[str, object] = {}
    if (folder / MANIFEST_NAME).is_file():
        data = tomllib.loads((folder / MANIFEST_NAME).read_text(encoding="utf-8"))
    elif not (folder / DEFAULT_ENTRY).is_file():
        raise ValueError(f"needs {MANIFEST_NAME} or {DEFAULT_ENTRY}")

    def text(key: str, default: str) -> str:
        value = data.get(key, default)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{MANIFEST_NAME}: {key} must be a non-empty string")
        return value.strip()

    name, factory = text("name", folder.name), text("factory", DEFAULT_FACTORY)
    if not name.replace("-", "_").isidentifier():
        raise ValueError(f"addon name {name!r} must be letters, digits, '_' or '-'")
    if not factory.isidentifier():
        raise ValueError(f"factory {factory!r} is not an identifier")
    return AddonManifest(name=name, version=text("version", "0.0.0"), root=folder.resolve(),
                         entry=confined_entry(folder, text("entry", DEFAULT_ENTRY)), factory=factory)


def _error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def _import(manifest: AddonManifest) -> ModuleType:
    safe = "".join(char if char.isalnum() else "_" for char in manifest.name)
    module_name = f"symphony_addon_{safe}_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(module_name, manifest.entry)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {manifest.entry.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except (Exception, SystemExit):
        sys.modules.pop(module_name, None)
        raise
    return module


def _load_one(folder: Path, reserved_names: Collection[str], seen: set[str]) -> LoadedAddon | AddonFailure:
    try:
        manifest = read_manifest(folder)
    except Exception as exc:
        return AddonFailure(folder.name, "manifest", _error(exc))
    if manifest.name in reserved_names:
        return AddonFailure(manifest.name, "manifest", f"addon {manifest.name!r} uses a built-in name and was not loaded")
    if manifest.name in seen:
        return AddonFailure(manifest.name, "manifest", "duplicate addon name")
    seen.add(manifest.name)
    try:
        module = _import(manifest)
    except (Exception, SystemExit) as exc:  # addon code is untrusted
        return AddonFailure(manifest.name, "import", _error(exc))
    factory = module.__dict__.get(manifest.factory)
    if not callable(factory):
        return AddonFailure(manifest.name, "import", f"no callable {manifest.factory}()")
    recorder = AddonRecorder()
    try:
        factory(recorder)
    except Exception as exc:
        return AddonFailure(manifest.name, "setup", _error(exc))
    dispose = module.__dict__.get("dispose")
    return LoadedAddon(name=manifest.name, version=manifest.version, root=manifest.root,
                       tools=tuple(recorder.tools), commands=tuple(recorder.commands),
                       subscriptions=tuple(recorder.subscriptions),
                       ui_components=tuple(recorder.ui_components), dispose=dispose if callable(dispose) else None)


def load_addons(roots: Iterable[Path], *, reserved_names: Collection[str] = ()) -> ExtensionSnapshot:
    """Load every addon folder under ``roots`` (skipping ``.``/``_`` names). Reserved names are rejected."""
    folders = [path for root in roots if root.is_dir() for path in sorted(root.iterdir())
               if path.is_dir() and not path.name.startswith((".", "_"))]
    loaded, failed, notices, seen = [], [], [], set()
    for folder in folders:
        outcome = _load_one(folder, reserved_names, seen)
        if isinstance(outcome, LoadedAddon):
            loaded.append(outcome)
            continue
        failed.append(outcome)
        if "built-in name" in outcome.error:
            notices.append(outcome.error)
    return ExtensionSnapshot(tuple(loaded), tuple(failed), tuple(notices))


def dispatch_event(snapshot: ExtensionSnapshot, event: str, payload: EventPayload) -> tuple[AddonFailure, ...]:
    """Call each active handler for ``event``; a raising handler fails only its own call."""
    failures = []
    for addon_name, subscription in snapshot._subscriptions_by_event.get(event, ()):
        if not subscription.active:
            continue
        try:
            subscription.handler(event, payload)
        except Exception as exc:
            logger.warning("addon %s hook %s failed", addon_name, event, exc_info=True)
            failures.append(AddonFailure(addon_name, "hook", _error(exc)))
    return tuple(failures)


def dispose_addons(addons: Iterable[LoadedAddon]) -> tuple[AddonFailure, ...]:
    """Turn off each addon's handlers and call its optional ``dispose``."""
    failures = []
    for addon in addons:
        for subscription in addon.subscriptions:
            subscription.cancel()
        if addon.dispose is None:
            continue
        try:
            addon.dispose()
        except Exception as exc:
            logger.warning("addon %s dispose failed", addon.name, exc_info=True)
            failures.append(AddonFailure(addon.name, "dispose", _error(exc)))
    return tuple(failures)
