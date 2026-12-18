from __future__ import annotations

from pathlib import Path
from typing import Any

from rich.style import Style
from rich.text import Text
from textual import events
from textual.widgets import Static

from coding_agent.tui.images import ImageAttachment, ImageModal
from coding_agent.tui.tools import generate_image_result
from coding_agent.tui.transcript import clip_text
from coding_agent.tui.widgets.call import ToolCallWidget, ToolOutcome

IMAGE_CHIP = "[Image 1]"


class ImageChipBody(Static):
    def action_open_image(self) -> None:
        self._open_owner_preview()

    def on_click(self, event: events.Click) -> None:
        if self._open_owner_preview():
            event.stop()

    def _open_owner_preview(self) -> bool:
        node = self.parent
        while node is not None:
            if isinstance(node, GenerateImageWidget):
                return node.open_preview()
            node = node.parent
        return False


class GenerateImageWidget(ToolCallWidget):
    keep_in_transcript = True

    def __init__(self, call_id: str, tool_name: str, *, workspace: Path | None = None) -> None:
        self.workspace = workspace
        super().__init__(call_id, tool_name)

    def _make_body(self) -> Static:
        return ImageChipBody()

    def _tool_title(self) -> tuple[str, str]:
        return ("Image", "└")

    def _summary(self) -> str:
        return str(self.arguments.get("path") or self.raw_arguments)

    def _result_summary(self) -> str:
        return generate_image_result(self.result)

    def set_result(self, result: Any, outcome: ToolOutcome | None = None) -> None:
        super().set_result(result, outcome)
        if self.status == "done":
            self.collapsed = False

    def _body_rows(self) -> list[Any]:
        rows: list[Any] = []
        summary = clip_text(self._summary(), 300)
        if summary:
            rows.append(Text(summary, style="#a4a4a4"))
        if self.status == "failed":
            if self.result:
                rows.append(Text(f"└  {self.result}", style="#d66b73"))
            return rows
        if self.status == "done":
            chip = Text()
            chip.append(IMAGE_CHIP, style=Style(color="#87b5b1", bold=True, underline=True))
            detail = self._result_summary()
            if detail:
                chip.append(f"  {detail}", style="#666666")
            rows.append(chip)
        return rows

    def open_preview(self) -> bool:
        workspace = self.workspace
        path = str(self.arguments.get("path") or "")
        if workspace is None or not path or self.status == "failed":
            return False
        try:
            root = workspace.resolve()
            candidate = Path(path).expanduser()
            target = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
            if not target.is_file():
                return False
            image = ImageAttachment.from_path(target, IMAGE_CHIP)
        except OSError:
            return False
        self.app.push_screen(ImageModal(image))
        return True
