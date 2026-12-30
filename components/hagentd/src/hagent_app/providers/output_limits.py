"""The output limit of a relayed call that has none (TASK-292.44).

Without a limit, the model can write more than the reservation. So the relay puts
the limit that it reserves into the request. The limit also counts the thinking of
the model, so a low limit can cut an answer. A high limit reserves much of a small
budget. So the relay starts with the first of ``STEPS`` that the model permits, and
takes a lower one when the reservation does not fit the rest of the budgets.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hagent_app.providers.catalogue import ModelCatalogue

STEPS = (32_000, 16_000, 8_000)
# The OpenAI models with a maximum below the first step. The provider refuses a
# higher limit. Source: the model pages of OpenAI (read 2026-12-30).
_OPENAI = (
    (re.compile(r"gpt-3\.5.*|gpt-4-(?:turbo|.*preview).*|gpt-4o-2024-05-13"), 4096),
    (re.compile(r"gpt-4(?:-\d{4}|-32k.*)?"), 8192),
    (re.compile(r"gpt-4o.*|chatgpt-4o.*|gpt-4\.5.*|gpt-5.*-chat.*"), 16_384),
)


def most_output(catalogue: ModelCatalogue, provider: str, model: str) -> int | None:
    """The highest output limit of a model, or ``None`` when none is known."""
    if provider == "openrouter":
        if listed := catalogue.max_output(model):
            return listed
        vendor, _, model = model.partition("/")
        provider = vendor
    if provider == "openai":
        return next((most for rule, most in _OPENAI if rule.fullmatch(model)), None)
    return None


def output_limits(
    least: int, *, most: int | None, room: int | None, thinking: int
) -> list[int]:
    """The limits to try, the highest one first. ``least`` is the last one: the
    setting ``chat_max_output_tokens``. No limit is above ``most``, the maximum of
    the model. A step above the last one is not above ``room``, the rest of the
    context window: the size of the input is an estimate and can be too high.
    ``thinking`` is the token budget for the thinking in the request: the limit must
    be higher."""
    steps = [step for step in STEPS if step > least]
    wanted = [thinking + step for step in (*steps, least)]
    if room is not None:
        room = max(room, wanted[-1])
    highest = min(value for value in (most, room, wanted[0]) if value is not None)
    return list(dict.fromkeys(max(1, min(step, highest)) for step in wanted))
