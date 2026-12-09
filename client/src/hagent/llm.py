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
    "list_models",
]


def ask(
    *,
    model: builtins.dict[str, Any],
    question: str,
    instructions: str | Unset | None = UNSET,
    max_output_tokens: int | Unset = UNSET,
) -> Any:
    """Ask a chat model one question and get its text answer. The model can be any model
    that the app knows and that the installation setting allowed_models allows. It gets
    no tools and no history: put what it needs in 'question'. The call counts towards
    your budget. To choose the model, call llm.list_models and compare the tier, prices
    and measured cost of models for the same job.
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
    model that the app knows; without 'model', the decision model of your pipeline
    settings applies. The call counts towards your budget.
    """
    return call("llm.decide", _models.LlmDecide, locals())


def list_models(  # noqa: PLR0913 - the arguments of the tool
    *,
    provider: str | Unset | None = UNSET,
    text: str | Unset | None = UNSET,
    reasoning: bool | Unset | None = UNSET,
    limit: int | Unset = UNSET,
    usage: str | Unset = UNSET,
    purpose: str | Unset | None = UNSET,
) -> Any:
    """List the chat models that the app knows: provider, model ID, context window,
    prices (USD per million tokens, or null), 'price_known' (false: a call usually
    fails), reasoning efforts, 'allowed' (false: the setting allowed_models refuses it),
    the operator 'tier' (light, standard, heavy) and 'note', and 'usage': the measured
    use by all agents for each purpose (job) in the window of the argument usage (7d,
    30d or none): calls, error rate and classes, time to first token, decode rate and
    USD per call, null below 20 samples. Compare models only for the same purpose.
    Filters: provider, text (ID or name), reasoning, purpose, limit (1 to 200, default
    50). Read only, no cost.
    """
    return call("llm.list_models", _models.LlmListModels, locals())
