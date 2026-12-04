"""The ``llm`` tools of the client library.

The app generates this file from its tool registry. Do not edit it.
"""

import builtins
from typing import Any

from hagent import _models
from hagent._call import UNSET, Unset, call

__all__ = [
    "ask",
    "decide",
]


def ask(
    *,
    model: builtins.dict[str, Any],
    question: str,
    instructions: str | Unset | None = UNSET,
    max_output_tokens: int | Unset = UNSET,
) -> Any:
    """Ask an allowed chat model one question and get its text answer. The model is your
    chat (fallback) model, your summary model (pipeline agents), a job model (code
    agents) or a model of your allowlist (self.get_pipeline shows
    core.guardrails.models). It gets no tools and no history: put what it needs in
    'question'. The call counts towards your budget.
    """
    return call("llm.ask", _models.LlmAsk, locals())


def decide(
    *,
    model: builtins.dict[str, Any] | Unset | None = UNSET,
    values: builtins.dict[str, Any],
    questions: builtins.list[Any],
) -> Any:
    """Judge with a decision model: a yes or no question, a choice of one option, a
    rating or a score. Use it for each judgement, decision, classification or estimate.
    Each answer has a probability. Send typed questions (yes_no, choice, score) about
    'values' in one request, in the format of a decision action. The model is a decision
    model of your allowlist; without 'model', the decision model of your pipeline
    settings applies. The call counts towards your budget.
    """
    return call("llm.decide", _models.LlmDecide, locals())
