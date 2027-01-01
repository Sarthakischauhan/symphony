from __future__ import annotations

NARROW_WIDTH = 60

BREAKPOINTS = [(0, "-narrow"), (NARROW_WIDTH, "-regular")]

NARROW_CSS = """
.-narrow .modal-pane {
    width: 100%;
    height: 100%;
    padding: 1 1;
}

.-narrow #context-pane,
.-narrow #stats-pane,
.-narrow #usage-pane,
.-narrow #extensions-pane,
.-narrow #provider-pane,
.-narrow #content-pane,
.-narrow #diff-pane,
.-narrow #learning-pane {
    width: 100%;
    max-height: 100%;
    padding: 0 1;
}

.-narrow #context-list {
    padding: 1 0;
}

.-narrow #approval-menu.permission-menu,
.-narrow #slash-menu.question-menu {
    max-height: 55%;
}

.-narrow #extensions-subtitle {
    height: auto;
}

.-narrow .modal-footer {
    height: auto;
}

.-narrow #provider-pane > #modal-close {
    dock: top;
    width: 100%;
}

.-narrow #provider-pane #onboard-title {
    padding: 0 1;
    height: 2;
    min-height: 2;
}

.-narrow #provider-pane #onboard-subtitle,
.-narrow #onboard-subtitle {
    height: auto;
}

.-narrow .extension-card-header {
    layout: vertical;
    height: auto;
}

.-narrow .extension-card-header > Static {
    width: 100%;
    height: auto;
}

.-narrow #level-pane {
    padding-left: 1;
    padding-right: 1;
}
"""
