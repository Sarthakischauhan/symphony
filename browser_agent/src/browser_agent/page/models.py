from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

Operation = Literal["CLICK", "TYPE_TEXT", "SELECT", "SCROLL_DOWN", "SCROLL_UP", "WAIT", "PRESS_ENTER"]


class Element(BaseModel):
    index: int
    role: str
    name: str
    value: str = ""
    kind: Literal["click", "type", "select"] = "click"
    options: list[str] = Field(default_factory=list)
    secret: bool = False


class Observation(BaseModel):
    url: str
    title: str = ""
    elements: list[Element] = Field(default_factory=list)
    text: str = ""

    def find(self, index: Optional[int]) -> Optional[Element]:
        return next((element for element in self.elements if element.index == index), None)
