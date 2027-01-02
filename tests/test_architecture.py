from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MAX_AGENTS_MD_BYTES = 8000
BANNED_ATTR_BUILTINS = frozenset({"getattr", "hasattr"})
TOOL_BASE_NAMES = frozenset({"Tool", "WorkspaceTool"})

FORBIDDEN_IMPORTS: dict[str, frozenset[str]] = {
    "core_ai": frozenset({"core_harness", "coding_agent", "core_server"}),
    "core_harness": frozenset({"coding_agent", "core_server"}),
    "core_server": frozenset({"coding_agent"}),
    "coding_agent": frozenset(),
}


def _imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".", 1)[0])
    return roots


def _relative_imports(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.level > 0
    ]


def _banned_attr_calls(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in BANNED_ATTR_BUILTINS:
            hits.append((node.lineno, func.id))
        elif isinstance(func, ast.Attribute) and func.attr in BANNED_ATTR_BUILTINS and isinstance(func.value, ast.Name) and func.value.id == "builtins":
            hits.append((node.lineno, f"builtins.{func.attr}"))
    return hits


def _tool_subclasses(path: Path) -> list[tuple[int, str, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    hits: list[tuple[int, str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for base in node.bases:
            name = base.id if isinstance(base, ast.Name) else (base.attr if isinstance(base, ast.Attribute) else "")
            if name in TOOL_BASE_NAMES:
                hits.append((node.lineno, node.name, name))
    return hits


@pytest.mark.e2e
def test_package_dependency_direction() -> None:
    violations: list[str] = []
    for package, forbidden in FORBIDDEN_IMPORTS.items():
        src_root = ROOT / package / "src" / package
        for path in sorted(src_root.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            bad = sorted(_imported_roots(path) & forbidden)
            if bad:
                rel = path.relative_to(ROOT).as_posix()
                violations.append(f"{rel}: forbidden import(s) {', '.join(bad)}")
    assert not violations, "Dependency boundary violation(s):\n" + "\n".join(violations)


CODING_AGENT_ROOT_MODULES = frozenset({"__init__.py", "agent.py", "cli.py"})
CODING_AGENT_LAYERS: dict[str, int] = {
    "system": 0,
    "permissions": 1,
    "config": 2,
    "storage": 3,
    "extensions": 4,
    "tools": 5,
    "addons": 6,
    "runtime": 7,
    "agent": 8,
    "commands": 9, "protocols": 9, "run": 9, "bench": 9, "web": 9, "tui": 9,
    "cli": 10,
}
TOOLS_SUPPORTING_MODULES = frozenset({"__init__.py", "base.py", "toolset.py"})
CLI_PARSER_IMPORT = ("tui", "cli")


def _runtime_imports(path: Path) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    pending: list[ast.AST] = [ast.parse(path.read_text(encoding="utf-8"), filename=str(path))]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING":
            pending.extend(node.orelse)
            continue
        if isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module == "coding_agent":
            found.extend((node.lineno, f"coding_agent.{alias.name}") for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append((node.lineno, node.module))
        pending.extend(ast.iter_child_nodes(node))
    return found


@pytest.mark.e2e
def test_coding_agent_root_holds_only_its_entry_points() -> None:
    root = ROOT / "coding_agent" / "src" / "coding_agent"
    assert {path.name for path in root.glob("*.py")} == CODING_AGENT_ROOT_MODULES
    packages = {path.parent.name for path in root.glob("*/__init__.py")}
    assert packages | {"agent", "cli"} == set(CODING_AGENT_LAYERS)


@pytest.mark.e2e
def test_coding_agent_layers_only_import_downwards() -> None:
    violations: list[str] = []
    root = ROOT / "coding_agent" / "src" / "coding_agent"
    for path in sorted(root.rglob("*.py")):
        source = path.relative_to(root).with_suffix("").parts[0]
        if "bundled_plugins" in path.parts or source == "__init__":
            continue
        for lineno, module in _runtime_imports(path):
            target = module.split(".")[1] if module.startswith("coding_agent.") else ""
            if not target or (source, target) == CLI_PARSER_IMPORT:
                continue
            if CODING_AGENT_LAYERS[target] > CODING_AGENT_LAYERS[source]:
                violations.append(f"{path.relative_to(ROOT).as_posix()}:{lineno}: {source} imports {module}")
    assert not violations, "Layer violation(s):\n" + "\n".join(violations)


@pytest.mark.e2e
def test_no_relative_imports_in_workspace_packages() -> None:
    violations: list[str] = []
    for package in FORBIDDEN_IMPORTS:
        src_root = ROOT / package / "src" / package
        for path in sorted(src_root.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            lines = _relative_imports(path)
            if lines:
                rel = path.relative_to(ROOT).as_posix()
                violations.append(f"{rel}:{','.join(str(line) for line in lines)}")
    assert not violations, "Relative import(s) found:\n" + "\n".join(violations)


@pytest.mark.e2e
def test_no_getattr_or_hasattr_in_workspace_packages() -> None:
    violations: list[str] = []
    for package in FORBIDDEN_IMPORTS:
        src_root = ROOT / package / "src" / package
        for path in sorted(src_root.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            for lineno, name in _banned_attr_calls(path):
                rel = path.relative_to(ROOT).as_posix()
                violations.append(f"{rel}:{lineno}: banned {name}() call")
    assert not violations, "Banned getattr/hasattr call(s) found:\n" + "\n".join(violations)


@pytest.mark.e2e
def test_tools_live_only_in_tools_package() -> None:
    violations: list[str] = []
    coding_src = ROOT / "coding_agent" / "src" / "coding_agent"
    tools_dir = coding_src / "tools"
    for path in sorted(coding_src.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        if path.is_relative_to(tools_dir):
            continue
        for lineno, cls_name, base_name in _tool_subclasses(path):
            rel = path.relative_to(ROOT).as_posix()
            violations.append(f"{rel}:{lineno}: class {cls_name}({base_name}) must live in tools/")
    assert not violations, "Tool subclass(es) outside tools/:\n" + "\n".join(violations)


@pytest.mark.e2e
def test_every_module_in_tools_defines_a_tool() -> None:
    tools_dir = ROOT / "coding_agent" / "src" / "coding_agent" / "tools"
    helpers = [
        path.name for path in sorted(tools_dir.glob("*.py"))
        if path.name not in TOOLS_SUPPORTING_MODULES and not _tool_subclasses(path)
    ]
    assert helpers == [], f"Move to tools/support/: {helpers}"


@pytest.mark.e2e
def test_addons_never_ship_tools() -> None:
    violations: list[str] = []
    root = ROOT / "coding_agent" / "src" / "coding_agent"
    for path in sorted([*(root / "addons").rglob("*.py"), *(root / "extensions").rglob("*.py")]):
        if "__pycache__" in path.parts:
            continue
        for lineno, cls_name, base_name in _tool_subclasses(path):
            rel = path.relative_to(ROOT).as_posix()
            violations.append(f"{rel}:{lineno}: addon defines tool class {cls_name}({base_name})")
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "coding_agent.tools.base":
                rel = path.relative_to(ROOT).as_posix()
                violations.append(f"{rel}:{node.lineno}: addon imports coding_agent.tools.base")
    assert not violations, "Addon(s) shipping tools:\n" + "\n".join(violations)


MAX_AGENTS_MD_LINES = 60


@pytest.mark.e2e
def test_root_agents_md_stays_under_loader_cap() -> None:
    agents_md = ROOT / "AGENTS.md"
    assert agents_md.is_file(), "AGENTS.md must exist at repo root"
    size = agents_md.stat().st_size
    assert size <= MAX_AGENTS_MD_BYTES, f"AGENTS.md is {size} bytes (cap is {MAX_AGENTS_MD_BYTES})"
    lines = agents_md.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= MAX_AGENTS_MD_LINES, f"AGENTS.md is {len(lines)} lines (cap is {MAX_AGENTS_MD_LINES})"
    ignored = {".git", "node_modules", ".venv", "__pycache__", ".next", "dist", "out"}
    extra = [
        path.relative_to(ROOT).as_posix()
        for name in ("AGENTS.md", "CLAUDE.md")
        for path in sorted(ROOT.rglob(name))
        if not any(part in ignored for part in path.parts)
        and path.relative_to(ROOT).as_posix() != "AGENTS.md"
    ]
    assert extra == [], f"Only a single root AGENTS.md is allowed; found: {extra}"
