"""Keep published workspace dependency floors aligned with the release."""

import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]


def test_workspace_release_dependency_floors():
    projects = {}
    for directory in ("core_ai", "core_harness", "coding_agent", "core_server", "browser_agent"):
        with (ROOT / directory / "pyproject.toml").open("rb") as file:
            projects[directory] = tomllib.load(file)["project"]

    assert Version(projects["core_harness"]["version"]) >= Version("0.0.14")
    assert Version(projects["core_ai"]["version"]) >= Version("0.0.11")
    for directory, required in {
        "core_harness": ("symphony-core",),
        "coding_agent": ("symphony-core", "symphony-harness", "symphony-server"),
        "core_server": ("symphony-core", "symphony-harness"),
        "browser_agent": ("symphony-core", "symphony-harness"),
    }.items():
        dependencies = {req.name: req for req in map(Requirement, projects[directory]["dependencies"])}
        for name in required:
            specifier = dependencies[name].specifier
            if name == "symphony-server":
                minimum, previous = "0.0.2", "0.0.1"
            elif directory == "browser_agent":
                minimum, previous = "0.0.7", "0.0.6"
            elif name == "symphony-core":
                minimum, previous = "0.0.11", "0.0.10"
            else:
                minimum, previous = "0.0.14", "0.0.13"
            assert Version(minimum) in specifier, (directory, name)
            assert Version(previous) not in specifier, (directory, name)
