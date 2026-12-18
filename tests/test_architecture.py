from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_AGENTS_MD_BYTES = 8000

FORBIDDEN_IMPORTS: dict[str, frozenset[str]] = {
    "core_ai": frozenset({"core_harness", "coding_agent", "core_server", "browser_agent"}),
    "core_harness": frozenset({"coding_agent", "core_server", "browser_agent"}),
    "core_server": frozenset({"coding_agent", "browser_agent"}),
    "browser_agent": frozenset({"coding_agent", "core_server"}),
    "coding_agent": frozenset({"browser_agent"}),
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


def test_root_agents_md_stays_under_loader_cap() -> None:
    agents_md = ROOT / "AGENTS.md"
    size = agents_md.stat().st_size
    assert size <= MAX_AGENTS_MD_BYTES, f"AGENTS.md is {size} bytes (cap is {MAX_AGENTS_MD_BYTES})"
