"""Mermaid fences in the TUI: drawn with termaid when the `diagrams` extra is installed, plain code otherwise."""

from __future__ import annotations

import sys
from importlib.metadata import requires

import pytest
from rich.console import Console

from coding_agent.tui.transcript import DeferredMarkdown, render_mermaid

REPLY = "Flow:\n\n```mermaid\ngraph LR\n  A --> B\n```\n\nDone."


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
    prose, diagrams = render_mermaid(REPLY)
    assert diagrams == ()
    assert prose == REPLY
    text = rendered(DeferredMarkdown(REPLY))
    assert "graph LR" in text and "A --> B" in text and "Done." in text
    assert "Could not render diagram" not in text
