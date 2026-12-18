"""Ask the human a clarifying question and wait for an answer."""

from __future__ import annotations

import json

from pydantic import BaseModel, Field, model_validator

from coding_agent.tools.base import ToolArgsModel, WorkspaceTool
from core_harness import EventSink, current_tool_call_id

NO_HUMAN_ANSWER = "no human available; pick the safest reasonable option and continue"


class AskUserFailed(RuntimeError):
    """No human answered. The harness reports any raised error as ``status="error"``.

    The message is what the model reads: for an unattended run it carries the
    default and choices so the model picks one and keeps going.
    """


class QuestionOption(BaseModel):
    label: str = Field(..., min_length=1, description="Short answer text shown as the choice, e.g. 'Keep v1 API'.")
    description: str = Field(default="", description="One line on what this choice means or its trade-off.")
    preview: str = Field(default="", description="Optional plain-text or Markdown visual preview.")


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
        "One question for the simple form. Use either question or questions, not both."))
    questions: list[Question] = Field(default_factory=list, max_length=4, description=(
        "Up to four independent questions, each with its own options. Answers come back "
        "as JSON: {\"answers\": {id: answer}}."))
    choices: list[str] = Field(default_factory=list, description=(
        "Simple form only: preset answers to offer, e.g. ['yes', 'no']."))
    default: str = Field(default="", description=(
        "Simple form only: the answer used when the user just presses enter. Also "
        "reported back when no human is present."))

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


class AskUserTool(WorkspaceTool):
    name = "ask_user"
    sandbox_ready = True
    description = (
        "Ask the user a question and wait for the answer. Use it only when the task is "
        "blocked on a decision only they can make: unclear requirements, a choice "
        "between valid approaches with real trade-offs, or permission for a risky or "
        "irreversible step. Do not ask for facts you can find in the repo, with search, "
        "or with web_search, and do not ask whether to continue work you were asked to "
        "do. For one question, pass question, plus choices and default when there are "
        "a few real options. For several independent decisions, pass questions: each "
        "has an id, optional header, described options, and optional multi_select; the "
        "user may also type a custom answer. Returns the answer text, or JSON answers "
        "keyed by id for questions. In an unattended run nobody answers and the call "
        "fails; pick a sensible option yourself, say which, and continue."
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
            answers = {}
            for index, item in enumerate(questions, 1):
                options = item.get("options") or []
                labels = [option["label"] for option in options]
                call_id = current_tool_call_id.get()
                metadata = {"tool_call_id": call_id} if call_id else {}
                metadata["question_options"] = options
                metadata["multi_select"] = item.get("multi_select", False)
                metadata["question_header"] = item.get("header", "")
                metadata["question_index"] = index
                metadata["question_count"] = len(questions)
                answer = await sink.interaction.request_user_input(
                    question=item["question"], choices=labels, metadata=metadata,
                )
                if item.get("multi_select"):
                    try:
                        selected = json.loads(answer)
                    except (ValueError, TypeError):
                        selected = None
                    answers[item["id"]] = selected if isinstance(selected, list) and all(
                        isinstance(value, str) for value in selected
                    ) else [answer] if answer else []
                else:
                    answers[item["id"]] = answer
            return json.dumps({"answers": answers}, ensure_ascii=False)
        question = question.strip()
        if not question:
            raise AskUserFailed("question must be a non-empty string")

        if self.unattended:
            # ApprovalAddon records the auto_decision; never block on a human here.
            hints = [f"default: {default}"] if default else []
            hints += [f"choices: {', '.join(choices)}"] if choices else []
            raise AskUserFailed("\n".join([NO_HUMAN_ANSWER, *hints]))

        if sink is None:
            raise AskUserFailed("interactive user questions require an interactive control plane")

        # The call id lets a host match the question to this call's
        # tool_execution_completed, like an approval's metadata.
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
