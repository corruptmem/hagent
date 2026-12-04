"""The installation list of allowed models (TASK-109).

The installation setting ``allowed_models`` is a backstop of the operator.
An agent can change its own model choices in its definition. It cannot
use a model that this list does not allow.

Terms:

- **Model key**: ``<provider>/<model>``, for example ``openai/gpt-6`` or
  ``openrouter/anthropic/claude-opus-5.5``.
- **Entry**: one pattern of the list. ``fnmatch`` rules apply, case
  sensitive: ``*`` matches any text (also ``/``), ``?`` matches one
  character. Examples: ``openai/*``, ``openrouter/anthropic/claude-*``.

Rules:

- The list has no price limits. The installation daily budget limits cost.
- An unset list allows each model (the default ``["*"]``), so an upgrade
  does not stop a live agent.
- An agent model list (the definition ``guardrails.models``) can only
  narrow the list: each model of a definition must match an entry.
- Two points check the list: the definition check at each save, and the
  provider at each model call that it charges to an agent.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import Field

from hagent_app.providers.errors import ProviderError

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition

# One entry: a provider name, a slash, and a model pattern with no space.
ENTRY_PATTERN = r"^[a-z0-9_-]+/\S+$"
MAX_ENTRIES = 200
DEFAULT_ALLOWED_MODELS: tuple[str, ...] = ("*",)

AllowedModelEntry = Annotated[
    str, Field(min_length=3, max_length=200, pattern=ENTRY_PATTERN)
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


def definition_errors(
    patterns: Sequence[str], definition: AgentDefinition
) -> list[dict[str, Any]]:
    """The errors (API format) of each model of ``definition`` that
    ``patterns`` does not allow: the chat, summary, job and refusal
    fallback models, and each entry of the agent model list."""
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
    for index, entry in enumerate(definition.guardrails.models):
        found.append((("guardrails", "models", index), entry.provider, entry.model))
    return [
        {
            "loc": list(loc),
            "msg": (
                f"the installation setting allowed_models does not allow "
                f"{model_key(provider, model)}"
            ),
            "type": "model_not_allowed",
        }
        for loc, provider, model in found
        if not model_allowed(patterns, provider, model)
    ]


__all__ = [
    "DEFAULT_ALLOWED_MODELS",
    "AllowedModelEntry",
    "ModelNotAllowedError",
    "definition_errors",
    "model_allowed",
    "model_key",
]
