"""Select a deterministic disjoint shard of pytest node IDs, including parameters.

Loaded explicitly by CI. Every xdist worker sees the identical collection and
shard selection. New tests are assigned automatically without editing the matrix.
"""
from __future__ import annotations

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--ci-shard", default="1/1", help="One-based test shard index/count")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    raw = config.getoption("--ci-shard")
    try:
        index, count = map(int, raw.split("/"))
        if not 1 <= index <= count:
            raise ValueError(raw)
    except ValueError as exc:
        raise pytest.UsageError("--ci-shard requires 1 <= index <= count, e.g. 2/4") from exc
    if count == 1:
        return
    # Round-robin a sorted collection so dense files (notably test_tui.py) are
    # spread across runners, but keep pytest's original execution order within
    # each shard. A parameterized test has its own stable node ID.
    chosen = {item.nodeid for item in sorted(items, key=lambda item: item.nodeid)[index - 1::count]}
    removed = [item for item in items if item.nodeid not in chosen]
    items[:] = [item for item in items if item.nodeid in chosen]
    config.hook.pytest_deselected(items=removed)
