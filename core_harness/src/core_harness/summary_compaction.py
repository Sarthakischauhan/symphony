"""``InferenceCompactor``: the model summarizes its own conversation before older turns are dropped.

The summary is asked for as one more message at the end of the conversation, with the
same system prompt, tools and settings as any turn, so the provider serves everything
before it from the prompt cache.
"""

from __future__ import annotations

import json
import logging
from typing import Awaitable, Callable, List, Optional, Sequence

from core_ai.content import text_from_content
from core_ai.types import Message

from core_harness.compaction import (
    KeepDropPlan,
    check_limits,
    compacted_message,
    plan_keep_drop,
    summary_body,
)
from core_harness.types import HarnessCancelled, HarnessLimitExceeded

logger = logging.getLogger(__name__)

Ask = Callable[[List[Message], str], Awaitable[str]]

UNKNOWN_CONTEXT_LIMIT = 200_000
_TEXT_PREVIEW_CHARS = 4_000
_TOOL_RESULT_PREVIEW_CHARS = 2_000
_TOOL_ARGS_PREVIEW_CHARS = 500

SUMMARY_PROMPT = """Your context is almost full. The older turns above are about to be removed and replaced by the summary you write now. Do not continue the task and do not call any tools. Reply with the summary only.

You will keep your instructions, the user's first task, the user's recent messages word for word, and your latest turns. Everything else is gone, so you must be able to carry on from the summary without redoing work or asking the user to repeat themselves.

If there is already a summary marked [compacted earlier context] above, update it. Carry over everything that still matters, correct what has changed, and leave out only what can no longer affect the work.

Use these sections and skip any that would be empty.

## Goal
What the user wants, with every constraint and everything they ruled out. Quote their wording when it matters.
## State
What is done, what is in progress, and the current state of everything you changed.
## Decisions
Each choice and its reason, including choices you later replaced.
## Failed attempts
What did not work: the exact call or command, the error, the cause if you know it, and whether it is fixed or still open. Group repeats and give the count.
## Next
The immediate next step, then open questions and blockers.

Rules:
- Keep exact identifiers: paths, names, commands, versions, error strings, IDs.
- Write facts, not narration. Say when something is unverified.
- Use short bullets. Be complete, but stay under about 1,000 words.
"""
SUMMARY_NUDGE = "\nYour last reply was not a summary. Do not call tools. Reply with the summary text only.\n"


class InferenceCompactor:

    def __init__(self, ask: Ask, *, keep_recent_tools: int = 32, target_tokens: Optional[int] = None,
                 prompt: str = SUMMARY_PROMPT, footer: Callable[[], str] = str) -> None:
        check_limits(keep_recent_tools, target_tokens)
        self.ask = ask
        self.keep_recent_tools, self.target_tokens = keep_recent_tools, target_tokens
        self.prompt = prompt
        self.footer = footer

    async def compact(self, messages: List[Message], *, turn: int, context_limit: Optional[int],
                      tokens_used: int, context_left: Optional[int]) -> List[Message]:
        plan = plan_keep_drop(messages, keep_recent_tools=self.keep_recent_tools,
                              target_tokens=self.target_tokens, tokens_used=tokens_used)
        if not plan.dropped:
            return messages
        body = await self.summarize(messages, plan, context_limit or UNKNOWN_CONTEXT_LIMIT)
        if not body:
            logger.warning("no model summary; keeping the previous one and a list of the dropped work")
            body = summary_body(plan.template_summary())
        return plan.assemble(compacted_message(body, tokens=plan.dropped_tokens, footer=self.footer()))

    async def summarize(self, messages: List[Message], plan: KeepDropPlan, context_limit: int) -> str:
        """Ask with the conversation as it is, then once more, and last with a shortened transcript."""
        reply = await self._attempt(messages, self.prompt)
        if reply == "":
            reply = await self._attempt(messages, self.prompt + SUMMARY_NUDGE)
        if not reply:
            earlier = [[plan.previous]] if plan.previous is not None else []
            transcript = render_dropped_turns([*earlier, *plan.dropped], max_chars=context_limit * 2)
            short = [*(m for m in plan.leading if m.role == "system"), Message(role="user", content=transcript)]
            reply = await self._attempt(short, self.prompt)
        return reply or ""

    async def _attempt(self, messages: List[Message], prompt: str) -> Optional[str]:
        try:
            return await self.ask(messages, prompt)
        except (HarnessCancelled, HarnessLimitExceeded):
            raise
        except Exception:
            logger.warning("compaction summary request failed", exc_info=True)
            return None


def render_dropped_turns(turns: Sequence[Sequence[Message]], *, max_chars: int) -> str:
    names: dict[str, str] = {}
    lines: List[str] = []
    for message in (message for turn in turns for message in turn):
        text = text_from_content(message.content).strip()
        if message.role == "tool":
            name = names.get(str(message.tool_call_id or ""), "tool")
            lines.append(f"tool[{name}]: {_clamp(text, _TOOL_RESULT_PREVIEW_CHARS)}")
            continue
        if text:
            lines.append(f"{message.role}: {text if _is_earlier_summary(message) else _clamp(text, _TEXT_PREVIEW_CHARS)}")
        for call in message.tool_calls or []:
            function = call.get("function") or {}
            names[str(call.get("id") or "")] = str(function.get("name") or "tool")
            lines.append(_tool_call_line(function))
    if sum(len(line) + 1 for line in lines) <= max_chars:
        return "\n".join(lines)
    head = _take(lines, max_chars // 2)
    tail = _take(lines[len(head):][::-1], max_chars - max_chars // 2)[::-1]
    return "\n".join([*head, f"… ({len(lines) - len(head) - len(tail)} lines omitted) …", *tail])


def _is_earlier_summary(message: Message) -> bool:
    return message.role == "user" and "<summary>\n" in text_from_content(message.content)


def _take(lines: List[str], budget: int) -> List[str]:
    taken: List[str] = []
    for line in lines:
        budget -= len(line) + 1
        if budget < 0:
            break
        taken.append(line)
    return taken


def _clamp(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _tool_call_line(function: dict) -> str:
    raw = function.get("arguments") or ""
    arguments = raw if isinstance(raw, str) else json.dumps(raw, sort_keys=True)
    return f"assistant → {function.get('name') or 'tool'}({_clamp(arguments, _TOOL_ARGS_PREVIEW_CHARS)})"
