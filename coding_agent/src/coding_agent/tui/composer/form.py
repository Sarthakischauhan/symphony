"""A multi-question ask_user form: steps, navigation, and recorded answers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

RECOMMENDED_SUFFIX = "(recommended)"


@dataclass(frozen=True)
class FormOption:
    label: str
    description: str = ""
    preview: str = ""
    recommended: bool = False

    @property
    def detail(self) -> str:
        return "\n".join(part for part in (self.description, self.preview) if part)

    @property
    def marked(self) -> bool:
        return self.recommended or _recommended_suffix(self.label) != ""


@dataclass(frozen=True)
class FormStep:
    id: str
    header: str
    question: str
    options: tuple[FormOption, ...] = ()
    multi_select: bool = False

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(option.label for option in self.options)

    @property
    def descriptions(self) -> dict[str, str]:
        return {option.label: option.detail for option in self.options if option.detail}

    @property
    def recommended(self) -> frozenset[str]:
        return frozenset(option.label for option in self.options if option.recommended)

    @property
    def default_index(self) -> int:
        for index, option in enumerate(self.options):
            if option.marked:
                return index
        return 0


@dataclass
class FormState:
    choice: int = 0
    checked: set[str] = field(default_factory=set)
    draft: str = ""


def _recommended_suffix(label: str) -> str:
    trimmed = label.rstrip()
    if trimmed.lower().endswith(RECOMMENDED_SUFFIX):
        return trimmed[-len(RECOMMENDED_SUFFIX):]
    return ""


def _parse_step(item: Mapping[str, Any], index: int) -> FormStep:
    options = []
    for option in item.get("options") or []:
        if not isinstance(option, Mapping):
            continue
        label = str(option.get("label") or "").strip()
        if not label:
            continue
        options.append(FormOption(
            label=label,
            description=str(option.get("description") or ""),
            preview=str(option.get("preview") or ""),
            recommended=bool(option.get("recommended")),
        ))
    return FormStep(
        id=str(item.get("id") or f"question-{index + 1}"),
        header=str(item.get("header") or ""),
        question=str(item.get("question") or ""),
        options=tuple(options),
        multi_select=bool(item.get("multi_select")),
    )


class QuestionForm:
    def __init__(self, steps: Iterable[Mapping[str, Any]]) -> None:
        self.steps = tuple(_parse_step(item, index) for index, item in enumerate(steps))
        if len(self.steps) < 2:
            raise ValueError("a question form needs at least two questions")
        self.states = [FormState(choice=step.default_index) for step in self.steps]
        self.answers: dict[str, str | list[str]] = {}
        self.index = 0

    @property
    def count(self) -> int:
        return len(self.steps)

    @property
    def submit_index(self) -> int:
        return len(self.steps)

    @property
    def reviewing(self) -> bool:
        return self.index == self.submit_index

    @property
    def current(self) -> FormStep | None:
        return None if self.reviewing else self.steps[self.index]

    @property
    def current_state(self) -> FormState | None:
        return None if self.reviewing else self.states[self.index]

    def answered(self, step: FormStep) -> bool:
        """A step counts as answered only if the answer carries something."""
        if step.id not in self.answers:
            return False
        answer = self.answers[step.id]
        return bool(answer.strip()) if isinstance(answer, str) else bool(answer)

    @property
    def complete(self) -> bool:
        return all(self.answered(step) for step in self.steps)

    def first_unanswered(self) -> int:
        return next(
            (index for index, step in enumerate(self.steps) if not self.answered(step)),
            self.submit_index,
        )

    def move(self, offset: int) -> None:
        self.index = (self.index + offset) % (self.submit_index + 1)

    def tabs(self) -> tuple[tuple[str, str], ...]:
        tabs: list[tuple[str, str]] = []
        for index, step in enumerate(self.steps):
            label = step.header.strip() or f"Question {index + 1}"
            if not self.reviewing and index == self.index:
                state = "current"
            elif step.id in self.answers:
                state = "answered"
            else:
                state = "pending"
            tabs.append((label, state))
        if self.reviewing:
            submit_state = "current"
        elif self.complete:
            submit_state = "answered"
        else:
            submit_state = "pending"
        tabs.append(("Submit", submit_state))
        return tuple(tabs)

    def review_rows(self) -> tuple[tuple[str, str, str], ...]:
        rows: list[tuple[str, str, str]] = []
        for index, step in enumerate(self.steps):
            label = step.header.strip() or f"Question {index + 1}"
            if step.id not in self.answers:
                rows.append((label, "not answered", "missing"))
                continue
            answer = self.answers[step.id]
            text = ", ".join(answer) if isinstance(answer, list) else answer.strip()
            rows.append((label, text or "(empty)", "done"))
        return tuple(rows)

    def question_hint(self) -> str:
        step = self.current
        assert step is not None
        action = "Enter review" if self.index == self.count - 1 else "Enter next"
        if step.multi_select:
            return f" ↑↓ move  ·  Space toggle  ·  Tab/←→ switch  ·  {action}  ·  type your own answer"
        if step.options:
            return f" ↑↓ choose  ·  Tab/←→ switch  ·  {action}  ·  type your own answer"
        return f" Type your answer  ·  Tab/←→ switch  ·  {action}"
