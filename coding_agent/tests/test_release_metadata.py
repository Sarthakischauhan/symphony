"""Keep published workspace dependency floors aligned with the release."""

import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]


def test_workspace_release_dependency_floors():
    projects = {}
    for directory in ("core_ai", "core_harness", "coding_agent", "core_server"):
        with (ROOT / directory / "pyproject.toml").open("rb") as file:
            projects[directory] = tomllib.load(file)["project"]

    for directory, minimum in {
        "core_ai": "0.0.16", "core_harness": "0.0.23", "coding_agent": "0.0.23", "core_server": "0.0.5",
    }.items():
        assert Version(projects[directory]["version"]) >= Version(minimum), directory
    for directory, floors in {
        "core_harness": {"symphony-core": ("0.0.16", "0.0.15")},
        "coding_agent": {
            "symphony-core": ("0.0.16", "0.0.15"),
            "symphony-harness": ("0.0.23", "0.0.22"),
            "symphony-server": ("0.0.5", "0.0.4"),
        },
        "core_server": {"symphony-core": ("0.0.16", "0.0.15"), "symphony-harness": ("0.0.22", "0.0.21")},
    }.items():
        dependencies = {req.name: req for req in map(Requirement, projects[directory]["dependencies"])}
        for name, (minimum, previous) in floors.items():
            specifier = dependencies[name].specifier
            assert Version(minimum) in specifier, (directory, name)
            assert Version(previous) not in specifier, (directory, name)
