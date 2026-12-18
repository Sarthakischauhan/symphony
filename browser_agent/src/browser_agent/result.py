from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

RunStatus = Literal["done", "blocked", "limited", "error"]


class BrowserRunResult(BaseModel):
    status: RunStatus
    output_text: str = ""
    goal: str = ""
    model: str = ""
    provider: str = ""
    message: str = ""
