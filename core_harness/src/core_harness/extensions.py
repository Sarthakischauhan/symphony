from __future__ import annotations

import importlib.util
import inspect
import logging
import re
import sys
import tomllib
import uuid
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path, PurePath
from types import ModuleType
from typing import Any, Awaitable, Callable, Collection, Iterable, Mapping, Optional, Protocol, Union

from core_harness.addons import (
    HOOKS,
    ChildPolicy,
    CloseHandler,
    CloseRegistration,
    ExtensionAddon,
    HookErrorCallback,
    HookHandler,
    HookRegistration,
    PromptProvider,
    PromptRegistration,
)
from core_harness.events import ControlPlaneEventType, Emit, event_name
from core_harness.tools import Tool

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
    name: str
    description: str
    handler: CommandHandler
    argument: str = ""


class ExtensionAPI(Protocol):
    async def emit(self, topic: str, payload: EventPayload) -> None: ...

    def register_tool(self, tool: Tool) -> None: ...

    def register_command(self, command: CommandSpec) -> None: ...

    def on(self, event: Union[str, AddonEvent], handler: EventHandler) -> Callable[[], None]: ...

    def hook(
        self,
        stage: str,
        handler: HookHandler,
        *,
        priority: int = 0,
        fail_closed: bool = False,
    ) -> Callable[[], None]: ...

    def contribute_prompt(self, provider: PromptProvider) -> Callable[[], None]: ...

    def on_close(self, handler: CloseHandler) -> Callable[[], None]: ...

    def on_child(self, policy: ChildPolicy = "share") -> None: ...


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
    dispose: Optional[Callable[[], object]] = None
    module_name: str = ""
    hooks: tuple[HookRegistration, ...] = ()
    prompts: tuple[PromptRegistration, ...] = ()
    closers: tuple[CloseRegistration, ...] = ()
    child_policy: ChildPolicy = "none"

    @property
    def has_lifecycle(self) -> bool:
        return bool(self.hooks or self.prompts or self.closers)


@dataclass(frozen=True)
class AddonFailure:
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
    async def emit(self, topic: str, payload: EventPayload) -> None:
        if self.publisher is None:
            raise PermissionError("Plugin event publishing is unavailable")
        if not re.fullmatch(r"[a-z][a-z0-9_.-]{0,79}", topic):
            raise ValueError("Invalid plugin event topic")
        namespace, publish = self.publisher
        await publish("plugin_event", {"plugin": namespace, "topic": topic, "data": dict(payload),
                                       **{k: payload[k] for k in ("run_id", "tool_call_id") if k in payload}})

    def __init__(self, publisher: tuple[str, Emit] | None = None) -> None:
        self.publisher = publisher
        self.tools: list[Tool] = []
        self.commands: list[CommandSpec] = []
        self.subscriptions: list[Subscription] = []
        self.hooks: list[HookRegistration] = []
        self.prompts: list[PromptRegistration] = []
        self.closers: list[CloseRegistration] = []
        self.child_policy: ChildPolicy = "none"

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

    def hook(
        self,
        stage: str,
        handler: HookHandler,
        *,
        priority: int = 0,
        fail_closed: bool = False,
    ) -> Callable[[], None]:
        if stage not in HOOKS:
            raise ValueError(f"unknown lifecycle hook: {stage!r}")
        if not callable(handler):
            raise TypeError("lifecycle hook handler must be callable")
        registration = HookRegistration(stage, handler, priority=priority, fail_closed=fail_closed)
        self.hooks.append(registration)
        return registration.cancel

    def contribute_prompt(self, provider: PromptProvider) -> Callable[[], None]:
        if not isinstance(provider, str) and not callable(provider):
            raise TypeError("prompt contributor must be a string or callable")
        registration = PromptRegistration(provider)
        self.prompts.append(registration)
        return registration.cancel

    def on_close(self, handler: CloseHandler) -> Callable[[], None]:
        if not callable(handler):
            raise TypeError("close handler must be callable")
        registration = CloseRegistration(handler)
        self.closers.append(registration)
        return registration.cancel

    def on_child(self, policy: ChildPolicy = "share") -> None:
        if policy not in {"none", "share"}:
            raise ValueError(f"unknown child policy: {policy!r}")
        self.child_policy = policy


def confined_entry(root: Path, entry: str) -> Path:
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
    name = _manifest_text(data, "name", folder.name)
    factory = _manifest_text(data, "factory", DEFAULT_FACTORY)
    if not name.replace("-", "_").isidentifier():
        raise ValueError(f"addon name {name!r} must be letters, digits, '_' or '-'")
    if not factory.isidentifier():
        raise ValueError(f"factory {factory!r} is not an identifier")
    return AddonManifest(
        name=name,
        version=_manifest_text(data, "version", "0.0.0"),
        root=folder.resolve(),
        entry=confined_entry(folder, _manifest_text(data, "entry", DEFAULT_ENTRY)),
        factory=factory,
    )


def load_addons(roots: Iterable[Path], *, reserved_names: Collection[str] = (),
                publishers: Mapping[Path, tuple[str, Emit]] | None = None) -> ExtensionSnapshot:
    folders = [path for root in roots if root.is_dir() for path in sorted(root.iterdir())
               if path.is_dir() and not path.name.startswith((".", "_"))]
    loaded, failed, notices, seen = [], [], [], set()
    for folder in folders:
        outcome = _load_one(folder, reserved_names, seen, (publishers or {}).get(folder.parent))
        if isinstance(outcome, LoadedAddon):
            loaded.append(outcome)
            continue
        failed.append(outcome)
        if "built-in name" in outcome.error:
            notices.append(outcome.error)
    return ExtensionSnapshot(tuple(loaded), tuple(failed), tuple(notices))


def dispatch_event(snapshot: ExtensionSnapshot, event: str, payload: EventPayload) -> tuple[AddonFailure, ...]:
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


def mount_loaded_addon(
    addon: LoadedAddon,
    *,
    on_failure: Optional[HookErrorCallback] = None,
    priority: int = 10,
) -> ExtensionAddon:
    return ExtensionAddon(
        addon.name,
        hooks=addon.hooks,
        prompts=addon.prompts,
        closers=addon.closers,
        child_policy=addon.child_policy,
        priority=priority,
        on_failure=on_failure,
    )


def dispose_addons(addons: Iterable[LoadedAddon]) -> tuple[AddonFailure, ...]:
    failures = []
    for addon in addons:
        for subscription in addon.subscriptions:
            subscription.cancel()
        for hook in addon.hooks:
            hook.cancel()
        for prompt in addon.prompts:
            prompt.cancel()
        try:
            for closer in addon.closers:
                if not closer.active:
                    continue
                closer.cancel()
                try:
                    outcome = closer.handler()
                    if inspect.iscoroutine(outcome):
                        outcome.close()
                except Exception as exc:
                    logger.warning("addon %s close handler failed", addon.name, exc_info=True)
                    failures.append(AddonFailure(addon.name, "dispose", _error(exc)))
            if addon.dispose is not None:
                outcome = addon.dispose()
                if inspect.iscoroutine(outcome):
                    outcome.close()
        except Exception as exc:
            logger.warning("addon %s dispose failed", addon.name, exc_info=True)
            failures.append(AddonFailure(addon.name, "dispose", _error(exc)))
        finally:
            if addon.module_name:
                sys.modules.pop(addon.module_name, None)
    return tuple(failures)


async def adispose_addons(addons: Iterable[LoadedAddon]) -> tuple[AddonFailure, ...]:
    failures = []
    for addon in addons:
        for subscription in addon.subscriptions:
            subscription.cancel()
        for hook in addon.hooks:
            hook.cancel()
        for prompt in addon.prompts:
            prompt.cancel()
        try:
            for closer in addon.closers:
                if not closer.active:
                    continue
                closer.cancel()
                try:
                    outcome = closer.handler()
                    if inspect.isawaitable(outcome):
                        await outcome
                except Exception as exc:
                    logger.warning("addon %s close handler failed", addon.name, exc_info=True)
                    failures.append(AddonFailure(addon.name, "dispose", _error(exc)))
            if addon.dispose is not None:
                outcome = addon.dispose()
                if inspect.isawaitable(outcome):
                    await outcome
        except Exception as exc:
            logger.warning("addon %s dispose failed", addon.name, exc_info=True)
            failures.append(AddonFailure(addon.name, "dispose", _error(exc)))
        finally:
            if addon.module_name:
                sys.modules.pop(addon.module_name, None)
    return tuple(failures)


def _manifest_text(data: Mapping[str, object], key: str, default: str) -> str:
    value = data.get(key, default)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{MANIFEST_NAME}: {key} must be a non-empty string")
    return value.strip()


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


def _load_one(folder: Path, reserved_names: Collection[str], seen: set[str], publisher: tuple[str, Emit] | None = None) -> LoadedAddon | AddonFailure:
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
    except (Exception, SystemExit) as exc:
        return AddonFailure(manifest.name, "import", _error(exc))
    factory = module.__dict__.get(manifest.factory)
    if not callable(factory):
        return AddonFailure(manifest.name, "import", f"no callable {manifest.factory}()")
    recorder = AddonRecorder(publisher)
    try:
        factory(recorder)
    except Exception as exc:
        return AddonFailure(manifest.name, "setup", _error(exc))
    dispose = module.__dict__.get("dispose")
    return LoadedAddon(name=manifest.name, version=manifest.version, root=manifest.root,
                       tools=tuple(recorder.tools), commands=tuple(recorder.commands),
                       subscriptions=tuple(recorder.subscriptions), dispose=dispose if callable(dispose) else None,
                       module_name=module.__name__, hooks=tuple(recorder.hooks), prompts=tuple(recorder.prompts),
                       closers=tuple(recorder.closers), child_policy=recorder.child_policy)
