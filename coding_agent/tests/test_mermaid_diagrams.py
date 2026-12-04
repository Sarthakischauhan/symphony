"""Mermaid fences in the TUI: drawn with termaid when the `diagrams` extra is installed, plain code otherwise."""

from __future__ import annotations

import sys
from functools import cache
from importlib.metadata import requires

import pytest
from rich.console import Console

from coding_agent.tui import mermaid
from coding_agent.tui.mermaid import render_mermaid
from coding_agent.tui.transcript import DeferredMarkdown

REPLY = "Flow:\n\n```mermaid\ngraph LR\n  A --> B\n```\n\nDone."
TWO_FENCES = REPLY + "\n\n```mermaid\ngraph TB\n  C --> D\n```\n"


@pytest.fixture(autouse=True)
def _clear_termaid_cache() -> None:
    mermaid._termaid_renderer.cache_clear()


def rendered(markdown: DeferredMarkdown) -> str:
    console = Console(width=80, record=True, color_system=None)
    console.print(markdown)
    return console.export_text()


def test_termaid_is_only_in_the_diagrams_extra() -> None:
    termaid = [req for req in requires("symphony-code") or () if req.startswith("termaid")]
    # Installed metadata may quote the marker either way.
    assert termaid and all(req.replace("'", '"').endswith('; extra == "diagrams"') for req in termaid)


def test_mermaid_fence_draws_a_diagram_with_termaid() -> None:
    pytest.importorskip("termaid")
    prose, diagrams = render_mermaid(REPLY)
    assert "```mermaid" not in prose
    assert len(diagrams) == 1 and diagrams[0].plain.strip()


def test_mermaid_fence_stays_a_code_block_without_termaid(monkeypatch: pytest.MonkeyPatch) -> None:
    # A None entry makes `import termaid` raise ImportError, as when the extra is not installed.
    monkeypatch.setitem(sys.modules, "termaid", None)
    mermaid._termaid_renderer.cache_clear()
    prose, diagrams = render_mermaid(REPLY)
    assert diagrams == ()
    assert prose == REPLY
    text = rendered(DeferredMarkdown(REPLY))
    assert "graph LR" in text and "A --> B" in text and "Done." in text
    assert "Could not render diagram" not in text


def test_missing_termaid_is_imported_once_for_every_fence(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}
    inner = mermaid._termaid_renderer.__wrapped__

    def counting() -> object:
        calls["n"] += 1
        return inner()

    monkeypatch.setattr(mermaid, "_termaid_renderer", cache(counting))
    monkeypatch.setitem(sys.modules, "termaid", None)
    assert render_mermaid(TWO_FENCES)[1] == ()
    assert render_mermaid(REPLY)[1] == ()
    assert calls["n"] == 1
    mermaid._termaid_renderer.cache_clear()
    assert render_mermaid(REPLY)[1] == ()
    assert calls["n"] == 2
