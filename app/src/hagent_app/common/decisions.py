"""The questions and answers of a decision request (task-51.3).

The pipeline handlers (a decision handler) and the model tools
(``self.decide`` and ``llm.decide``, which code agents call too) share
them. ``question_of`` turns a question spec into the question of the
decision client. ``answer_data`` gives the template form of an answer.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from hagent_app.providers.decisions import (
    ChoiceAnswer,
    ChoiceQuestion,
    Level,
    Question,
    Refusal,
    ScoreAnswer,
    ScoreQuestion,
    YesNoAnswer,
    YesNoQuestion,
)

Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
Text = Annotated[str, StringConstraints(min_length=1, max_length=4000)]
Label = Annotated[str, StringConstraints(min_length=1, max_length=200)]

MAX_QUESTIONS = 50


class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class YesNoSpec(_Spec):
    """A yes/no question. The answer is the probability of yes."""

    type: Literal["yes_no"]
    name: Name
    text: Text
    yes: Label | None = None
    no: Label | None = None


class ChoiceSpec(_Spec):
    """A choice question with 2 to 255 named options."""

    type: Literal["choice"]
    name: Name
    text: Text
    options: Annotated[dict[Label, Label], Field(min_length=2, max_length=255)]


class LevelSpec(_Spec):
    """One level of a score question."""

    label: Label
    description: Annotated[str, StringConstraints(max_length=200)] = ""


class ScoreSpec(_Spec):
    """A score question with 2 to 10 ordered levels (low first)."""

    type: Literal["score"]
    name: Name
    text: Text
    levels: Annotated[list[LevelSpec], Field(min_length=2, max_length=10)]


QuestionSpec = Annotated[
    YesNoSpec | ChoiceSpec | ScoreSpec, Field(discriminator="type")
]


def question_of(spec: YesNoSpec | ChoiceSpec | ScoreSpec) -> Question:
    """The question of the decision client for ``spec``."""
    if isinstance(spec, YesNoSpec):
        return YesNoQuestion(spec.name, spec.text, spec.yes, spec.no)
    if isinstance(spec, ChoiceSpec):
        return ChoiceQuestion(spec.name, spec.text, dict(spec.options))
    return ScoreQuestion(
        spec.name, spec.text, [Level(lv.label, lv.description) for lv in spec.levels]
    )


def answer_data(answer: Any) -> dict[str, Any]:
    """The template form of one decision answer."""
    if isinstance(answer, Refusal):
        return {"refused": True}
    if isinstance(answer, YesNoAnswer):
        return {"refused": False, "probability": answer.probability}
    if isinstance(answer, ChoiceAnswer):
        return {
            "refused": False,
            "choice": answer.choice,
            "probabilities": dict(answer.probabilities),
            "confidence": answer.confidence,
        }
    if isinstance(answer, ScoreAnswer):
        return {
            "refused": False,
            "score": answer.score,
            "probabilities": dict(answer.probabilities),
            "confidence": answer.confidence,
        }
    return {"refused": True}
