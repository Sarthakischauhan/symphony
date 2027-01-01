"""Ask the human a clarifying question and wait for an answer."""

from __future__ import annotations

import json
from typing import Any, Mapping

from pydantic import BaseModel, Field, model_validator

from coding_agent.tools.base import ToolArgsModel, WorkspaceTool
from core_harness import EventSink, current_tool_call_id

NO_HUMAN_ANSWER = "no human available; pick the safest reasonable option and continue"


class AskUserFailed(RuntimeError):
    pass


class QuestionOption(BaseModel):
    label: str = Field(..., min_length=1, description="Short answer text shown as the choice, e.g. 'Keep v1 API'.")
    description: str = Field(default="", description="One line on what this choice means or its trade-off.")
    preview: str = Field(default="", description="Optional plain-text or Markdown visual preview.")
    recommended: bool = Field(default=False, description=(
        "Set true on the choice you recommend when one is clearly best; the card marks it Recommended."))


class Question(BaseModel):
    id: str = Field(..., min_length=1, description="Unique key for this question; the answer is returned under it.")
    header: str = Field(default="", description="Short label of a few words, e.g. 'Database'.")
    question: str = Field(..., min_length=1, description="The full question, ending with a question mark.")
    options: list[QuestionOption] = Field(default_factory=list, max_length=4, description=(
        "Up to four distinct choices. The user can always type their own answer instead."))
    multi_select: bool = Field(default=False, description=(
        "Set true when more than one option can apply; the answer is then a list of labels."))


class AskUserArgs(ToolArgsModel):
    question: str = Field(default="", description=(
        "One question. Use either question or questions, not both."))
    questions: list[Question] = Field(default_factory=list, max_length=4, description=(
        "Up to four independent questions, shown together as one form in the terminal app. "
        "Answers come back as JSON: {\"answers\": {id: answer}}."))
    choices: list[str] = Field(default_factory=list, description=(
        "Preset answers for a single question, e.g. ['yes', 'no']."))
    default: str = Field(default="", description=(
        "Answer used for a single question when the user just presses enter; also "
        "reported when no human is present."))

    @model_validator(mode="after")
    def validate_questions(self) -> "AskUserArgs":
        if bool(self.question.strip()) == bool(self.questions):
            raise ValueError("provide either question or questions")
        ids = [item.id for item in self.questions]
        if len(ids) != len(set(ids)):
            raise ValueError("question ids must be unique")
        for item in self.questions:
            if not item.id.strip() or not item.question.strip():
                raise ValueError("question ids and text must not be blank")
            labels = [option.label for option in item.options]
            if any(not label.strip() for label in labels) or len(labels) != len(set(labels)):
                raise ValueError("option labels must be non-blank and unique")
        return self


def _question_steps(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": item["id"],
            "header": item.get("header", ""),
            "question": item["question"],
            "options": [dict(option) for option in item.get("options") or []],
            "multi_select": bool(item.get("multi_select", False)),
        }
        for item in questions
    ]


def _question_metadata(
    item: Mapping[str, Any], index: int, count: int, steps: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "question_options": item.get("options") or [],
        "multi_select": bool(item.get("multi_select", False)),
        "question_header": item.get("header", ""),
        "question_index": index,
        "question_count": count,
    }
    call_id = current_tool_call_id.get()
    if call_id:
        metadata["tool_call_id"] = call_id
    if steps is not None:
        metadata["questions"] = steps
    return metadata


def _multi_answer(answer: str) -> list[str]:
    try:
        selected = json.loads(answer)
    except (ValueError, TypeError):
        selected = None
    if isinstance(selected, list) and all(isinstance(value, str) for value in selected):
        return selected
    return [answer] if answer else []


def _question_answer(item: Mapping[str, Any], value: Any) -> str | list[str]:
    if item.get("multi_select"):
        if isinstance(value, list) and all(isinstance(entry, str) for entry in value):
            return value
        return _multi_answer("" if value is None else str(value))
    return "" if value is None else str(value)


def _form_answers(answer: str, questions: list[dict[str, Any]]) -> dict[str, str | list[str]] | None:
    try:
        payload = json.loads(answer)
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("answers"), dict):
        return None
    answers = payload["answers"]
    if not all(item["id"] in answers for item in questions):
        return None
    return {item["id"]: _question_answer(item, answers[item["id"]]) for item in questions}


class AskUserTool(WorkspaceTool):
    name = "ask_user"
    description = (
        "Ask the user a question and wait for the answer. Use it only when blocked on "
        "a decision only they can make: unclear requirements, a real trade-off, or "
        "permission for a risky or irreversible step; do not ask for facts the repo or "
        "tools can answer, or whether to continue. Use question (with optional choices "
        "and default) for one question, or questions (id, optional header, described "
        "options, optional multi_select, recommended on the advised option) for up to "
        "four; the user may also type a custom answer. Returns the answer text or JSON "
        "answers keyed by id. Unattended, nobody answers: pick the safest option and "
        "continue."
    )
    args_model = AskUserArgs

    def __init__(self, workspace: str, *, unattended: bool = False) -> None:
        self.unattended = unattended
        super().__init__(workspace)

    async def run(
        self,
        question: str = "",
        choices: list[str] | None = None,
        default: str = "",
        sink: EventSink | None = None,
        questions: list[dict] | None = None,
    ) -> str:
        if questions:
            if self.unattended:
                raise AskUserFailed(f"{NO_HUMAN_ANSWER}\nquestions: {json.dumps(questions)}")
            if sink is None:
                raise AskUserFailed("interactive user questions require an interactive control plane")
            steps = _question_steps(questions)
            first = questions[0]
            answer = await sink.interaction.request_user_input(
                question=first["question"],
                choices=[option["label"] for option in first.get("options") or []],
                metadata=_question_metadata(first, 1, len(questions), steps=steps),
            )
            submitted = _form_answers(answer, questions)
            if submitted is not None:
                return json.dumps({"answers": submitted}, ensure_ascii=False)
            answers: dict[str, str | list[str]] = {first["id"]: _question_answer(first, answer)}
            for index, item in enumerate(questions[1:], 2):
                answer = await sink.interaction.request_user_input(
                    question=item["question"],
                    choices=[option["label"] for option in item.get("options") or []],
                    metadata=_question_metadata(item, index, len(questions)),
                )
                answers[item["id"]] = _question_answer(item, answer)
            return json.dumps({"answers": answers}, ensure_ascii=False)
        question = question.strip()
        if not question:
            raise AskUserFailed("question must be a non-empty string")

        if self.unattended:
            hints = [f"default: {default}"] if default else []
            hints += [f"choices: {', '.join(choices)}"] if choices else []
            raise AskUserFailed("\n".join([NO_HUMAN_ANSWER, *hints]))

        if sink is None:
            raise AskUserFailed("interactive user questions require an interactive control plane")

        call_id = current_tool_call_id.get()
        answer = await sink.interaction.request_user_input(
            question=question,
            choices=list(choices or []),
            default=default,
            metadata={"tool_call_id": call_id} if call_id else None,
        )
        answer = str(answer or "").strip()
        if not answer and default:
            return default
        return answer or ""
