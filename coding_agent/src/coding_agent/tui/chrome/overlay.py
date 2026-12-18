from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional

from rich.console import Group
from rich.text import Text
from textual.widgets import Static

from coding_agent.tui.chrome.status import DEFAULT_HINT
from coding_agent.tui.theme import SYMPHONY_COLORS

ArtifactEntry = tuple[str, str, Path]


class ComposerOverlay(Static):
    def __init__(self) -> None:
        super().__init__(id="composer-overlay")
        self.title = ""
        self.hint = DEFAULT_HINT
        self._hide_timer: Optional[object] = None
        self.display = False
        self.can_focus = False

    def show(
        self,
        title: str,
        hint: str = DEFAULT_HINT,
        *,
        seconds: float = 3.2,
        sticky: bool = False,
    ) -> None:
        self.title = title
        self.hint = hint
        body = Group(
            Text(title, style=f"bold {SYMPHONY_COLORS['string']}"),
            Text.from_markup(self._hint_markup(hint), style=SYMPHONY_COLORS["foreground"]),
        )
        self.update(body)
        self.display = True
        if self._hide_timer is not None:
            self._hide_timer.stop()
            self._hide_timer = None
        if not sticky:
            self._hide_timer = self.set_timer(seconds, self.hide)

    def hide(self) -> None:
        self.display = False
        self.title = ""
        self.hint = DEFAULT_HINT
        if self._hide_timer is not None:
            self._hide_timer.stop()
            self._hide_timer = None

    @staticmethod
    def _hint_markup(hint: str) -> str:
        lowered = hint.lower()
        marker = "ctrl+"
        index = lowered.find(marker)
        if index < 0:
            return hint
        end = index + len(marker)
        while end < len(hint) and hint[end].isalnum():
            end += 1
        return f"{hint[:index]}[b]{hint[index:end]}[/b]{hint[end:]}"


def artifact_key(path: Path) -> Path:
    version_dir = next(
        (
            parent
            for parent in path.parents
            if parent.name.startswith("v")
            and parent.name[1:].isdigit()
            and parent.parent.parent.name == "artifacts"
        ),
        None,
    )
    return version_dir.parent if version_dir is not None else path


@dataclass(frozen=True)
class SessionChrome:
    context_limit: Optional[int] = None
    tokens_used: int = 0
    costs: Mapping[str, float] = field(default_factory=dict)
    artifacts: Mapping[Path, ArtifactEntry] = field(default_factory=dict)
