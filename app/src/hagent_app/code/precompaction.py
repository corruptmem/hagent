"""Compaction before the prompt cache expires (TASK-99, design-code-first 11.3).

A **cache expiry compaction** compacts the conversation of a code agent
between two turns, shortly before the provider prompt cache of the
conversation expires. The compaction request is the request of the
conversation itself (Pydantic AI ``Agent.compact_history`` with the reason
``cache_expiry``), so the provider reads the history at the cached price.
The next turn then starts from a smaller history, and its first request
writes the cache for fewer tokens.

This module holds the parts that do not run a model:

- **Cost model** (``costs``). For one conversation it prices three options
  of the next turn with the price table of the meter (``PriceTable.cost``):

  - ``nothing``: the cache expires. The first request of the next turn
    writes the cache for the whole context. With the cold cache reset
    (TASK-194, ``code/cold_reset.py``) the next turn resets first and writes
    less. The model keeps the full write in that case, so that the warm
    compaction still runs. With no cold cache reset, a context at the
    compaction target makes the next turn compact first, and that
    compaction reads the context at the uncached price.
  - ``compact``: a compaction now reads the context at the cached price and
    writes a compaction item (output tokens). The next turn writes the cache
    for the compacted context (``COMPACTED_TOKENS``, an estimate of the
    instructions, the tool definitions, the item and the last reply).
  - ``longer``: the longest cache lifetime of the request form of the model
    (for example 12 hours on OpenAI, 1 hour on Anthropic). The next turn
    reads the context at the cached price, but each cache write of a turn
    costs more. The cache writes of the last turn stand for those of a turn.
    The app does not switch the lifetime. The number tells the operator
    whether the setting ``models.cache_lifetime`` would cost less.

- **Decision** (``decide``). The app compacts only when the compaction
  reads the conversation cache (``reads_cache``: the provider compaction of
  ``NativeCompaction``) and ``compact`` costs less than ``nothing``. The
  other path is a reset (``ResetCompaction``, TASK-167). It makes no model
  call and never reads the conversation cache, so its timing saves
  nothing.

- **Timing** (``due_window``). The cache expires one cache window after the
  request of the newest answer (``refusal.last_answer_at`` and
  ``refusal.cache_window``, as for the refusal fallback of TASK-90). The
  compaction is due ``lead`` before that time: ``LEAD``, or a third of the
  window for a short window.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from hagent_app.providers.cache import FORM_LIFETIMES, LIFETIME_SECONDS, CacheUse
from hagent_app.providers.prices import TokenUsage

if TYPE_CHECKING:
    from hagent_app.providers.cache import CacheEntry
    from hagent_app.providers.prices import PriceTable

# The repository event of each cache expiry compaction.
EVENT = "cache_compaction"
# The metadata key of a run of the step store that a cache expiry
# compaction wrote. The transcript does not show such a run as a turn.
META_CACHE = "hagent_cache_compaction"
# The run ID suffix of such a run: ``code-<agent ID>-<turn ID>-cache``.
RUN_SUFFIX = "-cache"
# The estimate of the context after a compaction: the instructions, the
# tool definitions, the compaction item and the last reply.
COMPACTED_TOKENS = 20_000
# The estimate of the compaction item (output tokens of the compaction).
ITEM_TOKENS = 3_000
# The compaction is due this long before the cache expires.
LEAD = timedelta(minutes=3)
# No compaction starts later than this before the expiry: the request
# would reach the provider after the cache expired.
LATEST = timedelta(seconds=30)


@dataclass(frozen=True, slots=True)
class Costs:
    """The input cost in USD of the start of the next turn, for each
    option. ``longer`` is ``None`` when the form has no longer lifetime."""

    nothing: Decimal
    compact: Decimal
    longer: Decimal | None = None
    longer_lifetime: str | None = None

    def to_data(self) -> dict[str, float | str | None]:
        return {
            "nothing_usd": float(self.nothing),
            "compact_usd": float(self.compact),
            "longer_usd": None if self.longer is None else float(self.longer),
            "longer_lifetime": self.longer_lifetime,
        }


def _cost(
    prices: PriceTable,
    provider: str,
    model: str,
    usage: TokenUsage,
    cache: CacheUse | None,
) -> Decimal:
    return prices.cost(provider, model, usage, cache).usd


def _longer(entry: CacheEntry | None, use: CacheUse) -> tuple[str, Decimal] | None:
    """The longest lifetime of the form of ``entry`` that is longer than
    ``use``, with its write multiplier, or ``None``."""
    if entry is None:
        return None
    current = LIFETIME_SECONDS.get(use.lifetime, 0)
    found: tuple[str, Decimal] | None = None
    for lifetime in FORM_LIFETIMES[entry.form]:
        multiplier = entry.lifetimes.get(lifetime)
        if multiplier is None or LIFETIME_SECONDS[lifetime] <= current:
            continue
        if found is None or LIFETIME_SECONDS[lifetime] > LIFETIME_SECONDS[found[0]]:
            found = (lifetime, multiplier)
    return found


def costs(  # noqa: PLR0913 - one argument for each input of the model
    prices: PriceTable,
    provider: str,
    model: str,
    *,
    cache: CacheUse,
    entry: CacheEntry | None,
    context: int,
    turn_writes: int,
    target: int | None = None,
) -> Costs:
    """The costs of the three options (module docstring). ``context`` is
    the context of the newest response in tokens, ``turn_writes`` the cache
    write tokens of the last turn. ``target`` is the compaction target of a
    turn when the next turn gets no cold cache reset, else ``None``. Raise
    ``PriceUnknownError`` for a model with no price."""
    after = min(context, COMPACTED_TOKENS)
    cached = TokenUsage(input_tokens=context, cache_read_tokens=context)
    item = TokenUsage(output_tokens=ITEM_TOKENS)
    write_after = TokenUsage(input_tokens=after, cache_write_tokens=after)
    compact = (
        _cost(prices, provider, model, cached, cache)
        + _cost(prices, provider, model, item, cache)
        + _cost(prices, provider, model, write_after, cache)
    )
    if target is not None and context >= target:
        # The next turn compacts first, on a cold cache.
        nothing = (
            _cost(prices, provider, model, TokenUsage(input_tokens=context), cache)
            + _cost(prices, provider, model, item, cache)
            + _cost(prices, provider, model, write_after, cache)
        )
    else:
        write_all = TokenUsage(input_tokens=context, cache_write_tokens=context)
        nothing = _cost(prices, provider, model, write_all, cache)
    longer = _longer(entry, cache)
    if longer is None:
        return Costs(nothing, compact)
    lifetime, multiplier = longer
    long_use = CacheUse(lifetime, True, multiplier)
    writes = TokenUsage(input_tokens=turn_writes, cache_write_tokens=turn_writes)
    extra = _cost(prices, provider, model, writes, long_use) - _cost(
        prices, provider, model, writes, cache
    )
    return Costs(
        nothing,
        compact,
        _cost(prices, provider, model, cached, cache) + extra,
        lifetime,
    )


def decide(found: Costs, *, reads_cache: bool) -> bool:
    """True when a cache expiry compaction saves money (module docstring)."""
    return reads_cache and found.compact < found.nothing


def due_window(last_answer: datetime, window: timedelta) -> tuple[datetime, datetime]:
    """When the compaction is due, and when the cache expires."""
    expires = last_answer + window
    lead = min(LEAD, window / 3)
    return expires - lead, expires


def in_window(now: datetime, due: datetime, expires: datetime) -> bool:
    """True when a compaction can start at ``now``."""
    return due <= now <= expires - LATEST


@dataclass(frozen=True, slots=True)
class Plan:
    """A cache expiry compaction that is due for one agent.

    ``turn_id`` is the turn whose history the compaction compacts.
    ``model`` is the model choice of that turn (TASK-161), or ``None`` for
    the chat model of the definition: the compaction reads the cache of
    the model that wrote it.
    """

    turn_id: int
    due: datetime
    expires: datetime
    context: int
    costs: Costs
    model: dict[str, Any] | None = None
