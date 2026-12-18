from __future__ import annotations

from typing import Optional

from pydantic import BaseModel

from browser_agent.page.models import Operation


class Decision(BaseModel):
    operation: Operation
    click_target: Optional[int] = None
    type_target: Optional[int] = None
    type_value: str = ""
    select_index: Optional[int] = None
    select_option: str = ""

    def target_index(self) -> Optional[int]:
        if self.operation == "CLICK":
            return self.click_target
        if self.operation in {"TYPE_TEXT", "PRESS_ENTER"}:
            return self.type_target
        if self.operation == "SELECT":
            return self.select_index
        return None
