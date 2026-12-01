"""A coding agent whose subagent blocks until the test releases it (no network)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Optional

from core_ai.content import text_from_content
from core_ai.types import Message, StreamEvent
from core_harness import EventSink

from coding_agent import CodingAgent
from coding_agent.config.config import CodingAgentConfig, LearningConfig

CHILD_PROMPT = "Child task"


class GatedChildRegistry:
    """The child's run waits on ``release``; every other call answers at once."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.started = asyncio.Event()
        self.child_calls = 0

    async def aclose(self) -> None:
        return None

    async def stream(self, model_id: str, messages: list[Message], tools: list[dict], **kwargs: object):
        del model_id, tools, kwargs
        if any(message.role == "user" and text_from_content(message.content) == CHILD_PROMPT
               for message in messages):
            self.child_calls += 1
            self.started.set()
            await self.release.wait()
            yield StreamEvent(type="text_delta", delta="Child result")
        else:
            yield StreamEvent(type="text_delta", delta="Parent reply")
        yield StreamEvent(type="done")


def gated_agent(workspace: Path, registry: GatedChildRegistry, *, sink: Optional[EventSink] = None,
                session_id: Optional[str] = None) -> CodingAgent:
    return CodingAgent(
        registry=registry, model_id="fake:test", workspace=workspace, sink=sink, session_id=session_id,
        config=CodingAgentConfig(learning=LearningConfig(enabled=False)),
    )


async def spawn_child(agent: CodingAgent, registry: GatedChildRegistry) -> str:
    """Start the background child and wait until its model call is in flight."""
    response = await agent.harness.tools["spawn_agent"].execute(
        sink=agent.sink, args={"prompt": CHILD_PROMPT, "label": "Inspector"})
    await registry.started.wait()
    return json.loads(response)["child_id"]
