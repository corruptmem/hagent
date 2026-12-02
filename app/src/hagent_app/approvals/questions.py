"""The questions of an agent to the operator (TASK-86).

A question is free text, or a choice of 2 to 6 options with an optional
free-text answer. The options use the option type of the harness
``AskUser`` capability (``QuestionOption``: a label of at most 50
characters, an optional description of at most 200, no control
characters). ``AskUser`` itself blocks the run or defers the call, and it
has no free-text question, so hagent has its own tool (see the research note
of TASK-86).

Terms:

- **Free-text question**: a question with no options. The answer is text.
- **Choice question**: a question with options. The answer selects one
  option (or one or more with ``multi_select``), and can add text when
  ``allow_text`` is true.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_ai_harness.ask_user import QuestionOption

MAX_QUESTION_CHARS = 500
MIN_OPTIONS = 2
MAX_OPTIONS = 6
MAX_ANSWER_CHARS = 2000


def _printable(value: str) -> str:
    """Refuse control and format characters, as ``AskUser`` does. A line
    break is allowed."""
    if not all(
        c.isprintable() or c == "\n" or unicodedata.category(c) == "Zs" for c in value
    ):
        msg = "must not contain control characters or invisible formatting"
        raise ValueError(msg)
    return value


class OperatorQuestion(BaseModel):
    """One question of an agent to the operator."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid", frozen=True)

    question: str = Field(
        min_length=1,
        max_length=MAX_QUESTION_CHARS,
        description="The full question, short and plain. The operator reads it "
        "on a phone.",
    )
    options: tuple[QuestionOption, ...] = Field(
        default=(),
        max_length=MAX_OPTIONS,
        description="The choices: none for a free-text question, else 2 to 6.",
    )
    multi_select: bool = Field(
        default=False, description="True when the operator can pick more than one."
    )
    allow_text: bool = Field(
        default=True,
        description="True when the operator can add a short text to a choice.",
    )

    @field_validator("question")
    @classmethod
    def _question_is_printable(cls, value: str) -> str:
        return _printable(value)

    @model_validator(mode="after")
    def _options_fit(self) -> OperatorQuestion:
        if len(self.options) == 1:
            msg = f"give no options or {MIN_OPTIONS} to {MAX_OPTIONS} options"
            raise ValueError(msg)
        labels = [o.label.casefold() for o in self.options]
        if len(set(labels)) != len(labels):
            msg = "each option needs its own label"
            raise ValueError(msg)
        return self

    def data(self) -> dict[str, Any]:
        """The JSON form that the request row stores."""
        return {
            "question": self.question,
            "options": [
                {"label": o.label, "description": o.description} for o in self.options
            ],
            "multi_select": self.multi_select,
            "allow_text": self.allow_text or not self.options,
        }


class AnswerError(ValueError):
    """An answer that does not fit the question."""


def check_answer(
    question: Mapping[str, Any], selected: Sequence[str], text: str | None
) -> dict[str, Any]:
    """The stored answer of a question, or ``AnswerError``.

    ``question`` is the stored JSON form (``OperatorQuestion.data``).
    """
    labels = [str(o.get("label")) for o in question.get("options") or []]
    chosen = [str(s) for s in selected]
    cleaned = (text or "").strip()
    if cleaned:
        try:
            _printable(cleaned)
        except ValueError as err:
            raise AnswerError(str(err)) from None
        if len(cleaned) > MAX_ANSWER_CHARS:
            msg = f"the text has more than {MAX_ANSWER_CHARS} characters"
            raise AnswerError(msg)
    if not labels:
        if chosen:
            msg = "a free-text question has no options"
            raise AnswerError(msg)
        if not cleaned:
            msg = "the answer needs a text"
            raise AnswerError(msg)
        return {"selected": [], "text": cleaned}
    unknown = [c for c in chosen if c not in labels]
    if unknown:
        msg = f"not an option of the question: {unknown[0]!r}"
        raise AnswerError(msg)
    if len(set(chosen)) != len(chosen):
        msg = "an option is selected twice"
        raise AnswerError(msg)
    if len(chosen) > 1 and not question.get("multi_select"):
        msg = "the question takes one option"
        raise AnswerError(msg)
    if cleaned and not question.get("allow_text"):
        msg = "the question takes no text"
        raise AnswerError(msg)
    if not chosen and not cleaned:
        msg = "select an option or give a text"
        raise AnswerError(msg)
    return {"selected": chosen, "text": cleaned or None}
