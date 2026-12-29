"""What an effort cap (``machine.effort_caps``) means for one model.

Each rule here is closed: a model that no rule names has an effort, so a request
to it must name one. The profiles of Pydantic AI do not serve for this. They say
"no reasoning" also for a model that they do not know.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hagent_app.providers.catalogue import ModelCatalogue

# The OpenAI models before reasoning.
_OPENAI = re.compile(r"(?:chatgpt-4o|gpt-3\.5|gpt-4o|gpt-4(?:\.[15])?)(?:[-:].*)?")
# The Claude models with no effort: each one that is not in the list of the
# Anthropic page "Effort". They think only with the field ``thinking``.
_ANTHROPIC = re.compile(
    r"claude-(?:v?[12](?:[.-].*)?|instant(?:-.*)?|3-.*"
    r"|(?:opus|sonnet)-4(?:-[01])?(?:-\d{8})?"
    r"|(?:sonnet|haiku)-4-5(?:-\d{8})?)"
)


def has_effort(catalogue: ModelCatalogue, provider: str, model: str) -> bool:
    """False for a model that is known to have no reasoning effort."""
    if provider == "anthropic":
        return _ANTHROPIC.fullmatch(model) is None
    if provider == "openrouter":
        if catalogue.listed_without_reasoning(model):
            return False
        prefix, _, model = model.partition("/")
        if prefix != "openai":
            return True
    return _OPENAI.fullmatch(model) is None


def real_cap(catalogue: ModelCatalogue, provider: str, model: str, cap: str) -> str:
    """``minimal`` is ``low`` for a model that is not known to have ``minimal``: its
    lowest effort is ``low``."""
    if cap != "minimal":
        return cap
    entry = catalogue.get(provider, model)
    known = entry is not None and "minimal" in entry.reasoning_efforts
    return cap if known else "low"
