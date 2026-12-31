"""The installation list of allowed models (TASK-109).

The installation setting ``allowed_models`` is a backstop of the operator.
Each program chooses its own model. It cannot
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
- The relay offers the built-in model when permitted, then literal
  entries, then catalogue matches. A saved choice takes precedence.
- The provider checks the list at each model call that it charges to an
  agent. A save does not: an effort cap for a model that the list does not
  allow, or that the app does not know, has no effect.

A **known model** (TASK-157) is a model that the model catalogue lists
(``catalogue.py``), that the price table can price, or that a
``cache_lifetime_overrides`` entry names. A decision model is also known
when the list of decision models holds it. The provider refuses a call of
an agent to a model that it does not know (``ModelUnknownError``), before
any request. The family
rules of the cache table do not make a model known: they match each ID of
a family, also a typing error.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from fnmatch import fnmatchcase
from typing import Annotated

from pydantic import Field

from hagent_app.providers.errors import ProviderError

# One entry: a provider pattern, a slash and a model pattern, or a pattern
# that starts with a ``*``, which can match the provider and the slash. No
# spaces.
ENTRY_PATTERN = r"^(?:[a-z0-9_*?\[\]!-]+/\S+|\*[^\s/]*)$"
MAX_ENTRIES = 200
DEFAULT_ALLOWED_MODELS: tuple[str, ...] = ("*",)
# The model of a new agent, when the list permits it.
DEFAULT_MODEL = ("openai", "gpt-6-luna")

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


def first_offers(patterns: Sequence[str]) -> list[str]:
    """The ordered keys before the catalogue matches (TASK-281.6).

    The default model comes first, but a list that names it keeps its own order
    (TASK-296)."""
    keys = [entry for entry in patterns if not set(entry) & set("*?[")]
    default = model_key(*DEFAULT_MODEL)
    if default not in keys and model_allowed(patterns, *DEFAULT_MODEL):
        keys.insert(0, default)
    return list(dict.fromkeys(keys))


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


__all__ = [
    "DEFAULT_ALLOWED_MODELS",
    "AllowedModelEntry",
    "ModelNotAllowedError",
    "ModelUnknownError",
    "first_offers",
    "model_allowed",
    "model_key",
]
