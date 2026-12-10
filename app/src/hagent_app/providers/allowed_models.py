"""The installation list of allowed models (TASK-109).

The installation setting ``allowed_models`` is a backstop of the operator.
An agent can change its own model choices in its definition. It cannot
use a model that this list does not allow.

Terms:

- **Model key**: ``<provider>/<model>``, for example ``openai/gpt-6`` or
  ``openrouter/anthropic/claude-opus-5.5``.
- **Entry**: one pattern of the list. ``fnmatch`` rules apply, case
  sensitive: ``*`` matches any text (also ``/``), ``?`` matches one
  character. Examples: ``*`` (each model), ``openai/*``,
  ``openrouter/anthropic/claude-*``. An entry with no ``/`` must start
  with ``*``, for example ``*claude*``. Each model key starts with a
  provider and a ``/``, so ``claude-*`` can never match.

Rules:

- The list has no price limits. The installation daily budget limits cost.
- An unset list allows each model (the default ``["*"]``), so an upgrade
  does not stop a live agent. A save changes an empty list to ``["*"]``
  (TASK-231.5).
- An agent has no model list of its own (TASK-157). It can call each
  model that the app knows and that this list allows.
- Two points check the list: the definition check at each save, and the
  provider at each model call that it charges to an agent.

A **known model** (TASK-157) is a model that the model catalogue lists
(``catalogue.py``), that the price table can price, or that a
``cache_lifetime_overrides`` entry names. A decision model is also known
when the list of decision models holds it. The provider refuses a call of
an agent to a model that it does not know (``ModelUnknownError``), before
any request. A save also refuses a model that the app does not know
(error type ``model_unknown``): the definition check, the pipeline writes
of an agent and the setting of the refusal fallback model. The family
rules of the cache table do not make a model known: they match each ID of
a family, also a typing error.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import Field

from hagent_app.providers.errors import ProviderError

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition

# One entry: a provider pattern, a slash and a model pattern, or a pattern
# that starts with a ``*``, which can match the provider and the slash. No
# spaces.
ENTRY_PATTERN = r"^(?:[a-z0-9_*?\[\]!-]+/\S+|\*[^\s/]*)$"
MAX_ENTRIES = 200
DEFAULT_ALLOWED_MODELS: tuple[str, ...] = ("*",)

AllowedModelEntry = Annotated[
    str, Field(min_length=1, max_length=200, pattern=ENTRY_PATTERN)
]


def model_key(provider: str, model: str) -> str:
    """The model key of ``provider`` and ``model``."""
    return f"{provider}/{model}"


def model_allowed(patterns: Iterable[str], provider: str, model: str) -> bool:
    """True if an entry of ``patterns`` matches the model key."""
    key = model_key(provider, model)
    return any(p == "*" or fnmatchcase(key, p) for p in patterns)


class ModelNotAllowedError(ProviderError):
    """The installation list of allowed models does not allow a model."""

    def __init__(self, provider: str, model: str) -> None:
        self.provider = provider
        self.model = model
        super().__init__(
            f"the installation setting allowed_models does not allow "
            f"{model_key(provider, model)}"
        )


class ModelUnknownError(ProviderError):
    """The app does not know the model (``model_unknown``, TASK-157)."""

    code = "model_unknown"

    def __init__(self, provider: str, model: str) -> None:
        self.provider = provider
        self.model = model
        super().__init__(
            f"model_unknown: the app does not know the model "
            f"{model_key(provider, model)}. self.list_models lists the models "
            "that the app knows"
        )


def _definition_models(
    definition: AgentDefinition,
) -> list[tuple[tuple[str | int, ...], str, str]]:
    """The location, provider and model of each model of ``definition``:
    the chat, summary, job and refusal fallback models."""
    found: list[tuple[tuple[str | int, ...], str, str]] = []
    models = definition.models
    found.append((("models", "chat"), models.chat.provider, models.chat.model))
    if models.summary is not None:
        found.append(
            (("models", "summary"), models.summary.provider, models.summary.model)
        )
    found += [
        (("models", "jobs", job), ref.provider, ref.model)
        for job, ref in models.jobs.items()
    ]
    fallback = models.refusal_fallback
    if fallback is not None and not isinstance(fallback, str):
        found.append(
            (("models", "refusal_fallback"), fallback.provider, fallback.model)
        )
    return found


def definition_errors(
    patterns: Sequence[str], definition: AgentDefinition
) -> list[dict[str, Any]]:
    """The errors (API format) of each model of ``definition`` that
    ``patterns`` does not allow: the chat, summary, job and refusal
    fallback models."""
    return [
        {
            "loc": list(loc),
            "msg": (
                f"the installation setting allowed_models does not allow "
                f"{model_key(provider, model)}"
            ),
            "type": "model_not_allowed",
        }
        for loc, provider, model in _definition_models(definition)
        if not model_allowed(patterns, provider, model)
    ]


def unknown_message(provider: str, model: str) -> str:
    """The text of the error ``model_unknown`` of a save."""
    return (
        f"the app does not know the model {model_key(provider, model)}. "
        "The model catalogue (self.list_models, GET api/models/catalogue) "
        "lists the models that the app knows"
    )


def unknown_errors(
    known: Callable[[str, str], bool], definition: AgentDefinition
) -> list[dict[str, Any]]:
    """The errors (API format, type ``model_unknown``) of each model of
    ``definition`` that the app does not know (``known``)."""
    return [
        {
            "loc": list(loc),
            "msg": unknown_message(provider, model),
            "type": "model_unknown",
        }
        for loc, provider, model in _definition_models(definition)
        if not known(provider, model)
    ]


__all__ = [
    "DEFAULT_ALLOWED_MODELS",
    "AllowedModelEntry",
    "ModelNotAllowedError",
    "ModelUnknownError",
    "definition_errors",
    "model_allowed",
    "model_key",
    "unknown_errors",
    "unknown_message",
]
