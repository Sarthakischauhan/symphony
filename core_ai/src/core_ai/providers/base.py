from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, AsyncGenerator, Dict, List, Optional

from core_ai.types import Message, ModelSettings, StreamEvent


class BaseProvider(ABC):
    @abstractmethod
    async def stream(
        self,
        model_name: str,
        messages: List[Message],
        tools: List[Dict[str, Any]] = [],
        max_output_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        settings: Optional[ModelSettings] = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        pass
        yield StreamEvent(type="done", content_index=0)

    async def aclose(self) -> None:
        pass

    async def generate_image(
        self,
        model_name: str,
        prompt: str,
        output_format: str = "png",
    ) -> tuple[bytes, str]:
        del model_name, prompt, output_format
        raise NotImplementedError(
            f"{type(self).__name__} does not support image generation"
        )
