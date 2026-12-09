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
    your budget. To choose a model, call llm.list_models: it gives the operator tier,
    prices and the measured cost, speed and errors of each model for each job. Compare
    models only for the same job. Use the lightest tier that can do the task.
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
    """List the chat models that the app knows, for self.ask_model, a model handler or a
    job model: provider, model ID, context window, prices in USD per million tokens
    (input, output, cache read, cache write, or null), 'price_known' (false: a call
    usually fails with provider_error PriceUnknownError), reasoning support and efforts,
    the first-seen time, 'allowed' (false: the installation setting allowed_models
    refuses calls to it), and 'tier' (light, standard or heavy) and 'note': the
    judgement of the operator, or null. Optional filters: provider (openai, openrouter
    or anthropic), text (matches the ID or the name), reasoning (true: only models that
    take a reasoning effort), and limit (1 to 200, default 50). 'total' counts the
    matches before the limit; 'sources' gives the refresh time of each source. 'usage'
    gives the measured use of the model by all agents of this installation in the last 7
    days (argument usage: 7d, 30d, or none for no figures), for each purpose (job, for
    example code_sub_agent; at most 5 purposes, or only the one of the argument
    purpose): calls, error_rate and errors by class (refusal, timeout, other), time to
    first token p50 and p90 in seconds, decode rate p50 in output tokens per second, USD
    per call (mean and p90, without estimated_calls), and the first and last date. A
    figure is null below 20 samples; 'usage' is null with no call. Compare models only
    for the same purpose. Read only: no model call, no cost.
    """
    return call("llm.list_models", _models.LlmListModels, locals())
