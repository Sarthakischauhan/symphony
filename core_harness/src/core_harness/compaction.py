from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Protocol, Sequence

from core_ai.content import text_from_content
from core_ai.types import Message

from core_harness.context import (
    COMPACTED_CONTEXT_MARK,
    COMPACTION_CONTINUATION,
    ENVELOPE_TAG,
    _short,
    _tool_names,
    _tool_refs,
    estimate_prompt_tokens,
    is_turn_context,
    normalize_tool_protocol,
)

RECENT_TOKENS = 40_000
USER_MESSAGE_TOKENS = 20_000


class Compactor(Protocol):
    async def compact(self, messages: List[Message], *, turn: int, context_limit: Optional[int],
                      tokens_used: int, context_left: Optional[int]) -> List[Message]:
        ...


@dataclass
class KeepDropPlan:
    """``leading`` and ``pinned`` stay word for word, ``dropped`` becomes the summary, ``kept`` follows it.

    When anything is dropped, the ``previous`` summary is the first dropped block.
    """

    leading: List[Message] = field(default_factory=list)
    previous: Optional[Message] = None
    pinned: List[Message] = field(default_factory=list)
    dropped: List[List[Message]] = field(default_factory=list)
    kept: List[List[Message]] = field(default_factory=list)

    @property
    def dropped_messages(self) -> List[Message]:
        return _flatten(self.dropped)

    @property
    def dropped_tokens(self) -> int:
        return estimate_prompt_tokens(self.dropped_messages)

    def assemble(self, summary: Optional[Message]) -> List[Message]:
        middle = summary if self.dropped else self.previous
        return [*self.leading, *self.pinned, *([] if middle is None else [middle]), *_flatten(self.kept)]

    def template_summary(self) -> Optional[Message]:
        if not self.dropped:
            return None
        return summarize_dropped_turns(self.dropped, tokens=self.dropped_tokens, previous=self.previous)


class KeepSystemRecentCompactor:
    """Compacts without a model call: the summary only lists what was asked and which tools ran."""

    def __init__(self, keep_recent_tools: int = 32, target_tokens: Optional[int] = None) -> None:
        check_limits(keep_recent_tools, target_tokens)
        self.keep_recent_tools, self.target_tokens = keep_recent_tools, target_tokens

    async def compact(self, messages: List[Message], *, turn: int, context_limit: Optional[int],
                      tokens_used: int, context_left: Optional[int]) -> List[Message]:
        plan = plan_keep_drop(messages, keep_recent_tools=self.keep_recent_tools,
                              target_tokens=self.target_tokens, tokens_used=tokens_used)
        return plan.assemble(plan.template_summary()) if plan.dropped else messages


def check_limits(keep_recent_tools: int, target_tokens: Optional[int]) -> None:
    if keep_recent_tools < 1:
        raise ValueError("keep_recent_tools must be >= 1")
    if target_tokens is not None and target_tokens < 1:
        raise ValueError("target_tokens must be positive or None")


def dropped_turn_facts(turns: Sequence[Sequence[Message]]) -> List[str]:
    flat = _flatten(turns)
    names, refs = _tool_names(flat), _tool_refs(flat)
    asks = [_short(text_from_content(m.content), 120, 117) for m in flat if is_user_text(m)]
    results = [str(m.tool_call_id or "") for m in flat if m.role == "tool"]
    tools = Counter(names.get(call_id, "tool") for call_id in results)
    observed = list(dict.fromkeys(refs[call_id] for call_id in results if refs.get(call_id)))
    lines = []
    if asks:
        lines.append("User asks: " + _format_listing(asks, 6, lambda ask: f'"{ask}"'))
    if tools:
        lines.append("Tools used: " + ", ".join(f"{name}×{n}" if n > 1 else name for name, n in tools.items()))
    if observed:
        lines.append("Already observed: " + _format_listing(observed, 10))
    return lines


def summarize_dropped_turns(turns: Sequence[Sequence[Message]], *, tokens: int,
                            previous: Optional[Message] = None) -> Message:
    earlier = summary_body(previous) if previous is not None else ""
    return compacted_message("\n".join([*([earlier] if earlier else []), *dropped_turn_facts(turns)]), tokens=tokens)


def compacted_message(body: str, *, tokens: int, footer: str = "") -> Message:
    header = f"{COMPACTED_CONTEXT_MARK}\nOlder turns (~{tokens:,} tokens) were replaced by this summary."
    end = "\n".join(filter(None, (footer, COMPACTION_CONTINUATION)))
    return Message(role="user", content=f"{header}\n\n<summary>\n{body.strip()}\n</summary>\n\n{end}")


def compaction_header(dropped_messages: int, *, tokens: int) -> List[str]:
    """The opening lines of a summary, for a custom compactor. The built-in ones use ``compacted_message``."""
    return [COMPACTED_CONTEXT_MARK, f"Dropped {dropped_messages} earlier message(s) (~{tokens:,} tokens)."]


def compaction_target(target_tokens: Optional[int], context_limit: Optional[int]) -> Optional[int]:
    """A size to compact to, for a custom compactor: ``target_tokens``, or a third of the window."""
    if target_tokens is not None:
        return target_tokens
    return max(context_limit // 3, 1) if context_limit is not None else None


def summary_body(message: Message) -> str:
    text = text_from_content(message.content)
    inner = text.partition("<summary>\n")[2].rpartition("\n</summary>")[0]
    return inner or text.removeprefix(COMPACTED_CONTEXT_MARK).strip()


def plan_keep_drop(messages: List[Message], *, keep_recent_tools: int, target_tokens: Optional[int] = None,
                   tokens_used: Optional[int] = None, context_limit: Optional[int] = None) -> KeepDropPlan:
    """Keep the newest turns up to ``keep_recent_tools`` results and a token cap, whichever comes first.

    The newest turn always stays. The cap is ``target_tokens`` or a quarter of
    what the conversation uses now, so compacting always frees most of it.
    ``context_limit`` is accepted for older callers and changes nothing.
    """
    check_limits(keep_recent_tools, target_tokens)
    valid = normalize_tool_protocol(messages)
    used = estimate_prompt_tokens(valid) if tokens_used is None else tokens_used
    plan = KeepDropPlan(leading=valid[:1] if valid and valid[0].role == "system" else [])
    rest = valid[len(plan.leading):]
    task = next((m for m in rest if is_user_text(m)), None)
    if task is not None:
        plan.leading.append(task)
    summaries = [m for m in rest if _is_summary(m)]
    plan.previous = summaries[-1] if summaries else None
    blocks = _blocks([m for m in rest if m is not task and not _is_summary(m)])
    split = _recent_start(blocks, keep_recent_tools, min(target_tokens or RECENT_TOKENS, max(used // 4, 1)))
    older, plan.kept = blocks[:split], blocks[split:]
    plan.pinned = _newest_within([block[0] for block in older if is_user_text(block[0])],
                                 min(USER_MESSAGE_TOKENS, max(used // 8, 1)))
    pinned = {id(message) for message in plan.pinned}
    plan.dropped = [block for block in older if id(block[0]) not in pinned]
    if plan.dropped and plan.previous is not None:
        plan.dropped.insert(0, [plan.previous])
    return plan


def is_user_text(message: Message) -> bool:
    """Whether a person wrote this, as opposed to a summary, add-on context or a background report."""
    return message.role == "user" and not is_turn_context(message) and not _is_summary(message) \
        and not text_from_content(message.content).startswith(f"<{ENVELOPE_TAG}")


def _is_summary(message: Message) -> bool:
    return message.role == "user" and text_from_content(message.content).startswith(COMPACTED_CONTEXT_MARK)


def _recent_start(blocks: List[List[Message]], keep_recent_tools: int, max_tokens: int) -> int:
    has_tools = any(message.role == "tool" for message in _flatten(blocks))
    results = tokens = 0
    for index in range(len(blocks) - 1, -1, -1):
        results += sum(message.role == "tool" for message in blocks[index]) if has_tools else 1
        tokens += estimate_prompt_tokens(blocks[index])
        if index < len(blocks) - 1 and (results > keep_recent_tools or tokens > max_tokens):
            return index + 1
    return 0


def _newest_within(messages: List[Message], max_tokens: int) -> List[Message]:
    kept: List[Message] = []
    for message in reversed(messages):
        size = estimate_prompt_tokens([message])
        if size <= max_tokens:
            kept.insert(0, message)
            max_tokens -= size
    return kept


def _format_listing(items: List[str], limit: int, fmt: Callable[[str], str] = str) -> str:
    more = f"; … ({len(items) - limit} more)" if len(items) > limit else ""
    return "; ".join(map(fmt, items[:limit])) + more


def _flatten(blocks: Sequence[Sequence[Message]]) -> List[Message]:
    return [message for block in blocks for message in block]


def _blocks(messages: Sequence[Message]) -> List[List[Message]]:
    blocks: List[List[Message]] = []
    for message in messages:
        if message.role == "tool" and blocks and blocks[-1][0].role == "assistant" and blocks[-1][0].tool_calls:
            blocks[-1].append(message)
        else:
            blocks.append([message])
    return blocks
