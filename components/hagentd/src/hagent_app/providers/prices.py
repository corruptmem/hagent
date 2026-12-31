"""The price table.

The price table gives the cost of a call in USD from its token counts. It
has three layers. The first layer that knows the model wins:

1. Overrides from the ``price_overrides`` option.
2. The OpenRouter price lists, fetched once a day (only for OpenRouter).
3. genai-prices, the price library that Pydantic AI uses.
4. For an OpenAI chat model that genai-prices does not know: the OpenRouter
   price of its twin ``openai/<model>`` (TASK-156). The twin price must
   give an input and an output rate above zero. Else the price stays
   unknown, so that an unknown price never counts as zero cost.

A **price provider** is the provider name that the price layers use. It is
``openai`` for OpenAI chat and embeddings, ``openai-decisions`` for the
OpenAI Decisions API, and ``openrouter`` for all OpenRouter calls.

The Decisions API has the cache rates of the normal calls of its model, and it
does not charge output (OpenAI guide "Decisions", read 2026-12-30). genai-prices
has only its input rate, so the cache rates come from the price provider
``openai``.

Token counts follow the Pydantic AI convention: ``input_tokens`` includes
the cache-read and cache-write tokens. **Uncached input** is the input
tokens without the cache-read and cache-write tokens. ``output_tokens``
includes the reasoning tokens, so no layer prices the reasoning tokens
again.

A web search of the provider has a fee for each search (``SEARCH_USD``). It is part of
the cost, and not of the rates.

Each computed cost also gives the **rates**: the USD per million tokens of
each token type that the layer used. When a model has tiers, the rates are
those of the tier that applied.

A cache write can cost more for a longer cache lifetime (``cache.py``). The
cache-write rate of a call with a known lifetime is, in this order:

1. The rate for that lifetime in an override (``cache_write_lifetimes``).
2. For a lifetime that the request named: the input rate times the
   multiplier of the lifetime table.
3. The cache-write rate of the layer.

One Anthropic call can write with two lifetimes. Its cache lifetime is then the
longer one, and ``TokenUsage.cache_write_5m_tokens`` counts the other writes.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

from genai_prices import Usage, calc_price
from genai_prices.types import TieredPrices

from hagent_app.providers.cache import SHORT_WRITE, CacheUse
from hagent_app.providers.errors import PriceUnknownError

# The price provider of the OpenAI Decisions API.
DECISIONS = "openai-decisions"
MILLION = Decimal(1_000_000)
PICO = Decimal("1e12")
# The fee of one web search. OpenAI and Anthropic: their pricing pages, read 2026-12-30.
SEARCH_USD: Mapping[str, Decimal] = {
    "openai": Decimal("0.01"),
    "anthropic": Decimal("0.01"),
}
# The highest fee, when the fee is not known: only for a reservation or an estimate.
# OpenRouter: $0.015 for the engine Exa, and $0.001 for each of the results 11 to 25
# (``json_fields._SEARCH_OPTIONS``). Its answer has the real cost.
MOST_SEARCH_USD: Mapping[str, Decimal] = {**SEARCH_USD, "openrouter": Decimal("0.03")}


def to_pusd(usd: Decimal | float) -> int:
    """Convert USD to integer pico-USD."""
    return int((Decimal(str(usd)) * PICO).to_integral_value())


def from_pusd(pusd: int) -> Decimal:
    """Convert integer pico-USD to USD."""
    return Decimal(pusd) / PICO


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """The token counts of one call."""

    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    # Part of output_tokens. Only a record: no layer prices it again.
    reasoning_tokens: int = 0
    # Part of cache_write_tokens: the writes with the lifetime of 5 minutes in a
    # call with a longer cache lifetime. 0 when the split is not known.
    cache_write_5m_tokens: int = 0
    # The web searches of the provider. Each one has a fee (``SEARCH_USD``).
    web_searches: int = 0

    @property
    def uncached_input_tokens(self) -> int:
        """The input tokens without cache reads and cache writes."""
        return uncached_input(
            self.input_tokens, self.cache_read_tokens, self.cache_write_tokens
        )


def uncached_input(input_tokens: int, cache_read: int, cache_write: int) -> int:
    """The input tokens without cache reads and cache writes (never below 0)."""
    return max(input_tokens - cache_read - cache_write, 0)


@dataclass(frozen=True, slots=True)
class Rates:
    """Prices in USD per million tokens.

    A missing cache rate uses the input rate. ``min_input_tokens`` makes the
    rates a tier: they apply when the input has at least that many tokens.
    ``cache_write_lifetimes`` holds cache-write rates for single cache
    lifetimes (only overrides set them).
    """

    input: Decimal
    output: Decimal = Decimal(0)
    cache_read: Decimal | None = None
    cache_write: Decimal | None = None
    min_input_tokens: int = 0
    cache_write_lifetimes: Mapping[str, Decimal] = field(default_factory=dict)

    @property
    def cache_read_rate(self) -> Decimal:
        """The cache-read rate that applies (the input rate when unset)."""
        return self.input if self.cache_read is None else self.cache_read

    @property
    def cache_write_rate(self) -> Decimal:
        """The cache-write rate that applies (the input rate when unset)."""
        return self.input if self.cache_write is None else self.cache_write

    def for_cache(self, cache: CacheUse | None) -> Rates:
        """The rates with the cache-write rate of ``cache`` (module docstring)."""
        if cache is None:
            return self
        rate = self.cache_write_lifetimes.get(cache.lifetime)
        if rate is None and cache.sent and cache.write_multiplier is not None:
            rate = self.input * cache.write_multiplier
        if rate is None:
            return self
        return replace(self, cache_write=rate)

    def cost(self, usage: TokenUsage) -> Decimal:
        total = (
            usage.uncached_input_tokens * self.input
            + usage.cache_read_tokens * self.cache_read_rate
            + usage.cache_write_tokens * self.cache_write_rate
            + usage.output_tokens * self.output
        )
        return total / MILLION


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """The rates of one model: a base rate and optional higher tiers."""

    tiers: tuple[Rates, ...]
    dynamic: bool = False

    def rates_for(self, usage: TokenUsage) -> Rates:
        """The tier that applies to ``usage``."""
        rates = self.tiers[0]
        for tier in self.tiers[1:]:
            if usage.input_tokens >= tier.min_input_tokens:
                rates = tier
        return rates

    def cost(self, usage: TokenUsage) -> Decimal:
        return self.rates_for(usage).cost(usage)

    @property
    def starts(self) -> tuple[int, ...]:
        return tuple(t.min_input_tokens for t in self.tiers[1:])


@dataclass(frozen=True, slots=True)
class PricedCost:
    """A computed cost and the layer that gave the price."""

    usd: Decimal
    source: str
    version: str | None = None
    rates: Rates | None = None
    # The input sizes where the other tiers of the model start.
    starts: tuple[int, ...] = ()


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    return Decimal(str(value))


_OVERRIDE_KEYS = {
    "input",
    "output",
    "cache_read",
    "cache_write",
    "cache_write_lifetimes",
}


def rates_from_override(raw: Mapping[str, Any]) -> ModelPrice:
    """Build a ``ModelPrice`` from an override (USD per million tokens)."""
    unknown = set(raw) - _OVERRIDE_KEYS
    if unknown or "input" not in raw:
        msg = (
            "price override takes input, output, cache_read, cache_write and"
            f" cache_write_lifetimes: {raw}"
        )
        raise ValueError(msg)
    lifetimes = {
        str(k): Decimal(str(v))
        for k, v in (raw.get("cache_write_lifetimes") or {}).items()
        if v is not None
    }
    return ModelPrice(
        (
            Rates(
                input=Decimal(str(raw["input"])),
                output=_dec(raw.get("output")) or Decimal(0),
                cache_read=_dec(raw.get("cache_read")),
                cache_write=_dec(raw.get("cache_write")),
                cache_write_lifetimes=lifetimes,
            ),
        )
    )


def _per_million(value: Any) -> Decimal | None:
    per_token = _dec(value)
    return None if per_token is None else per_token * MILLION


def rates_from_openrouter(pricing: Mapping[str, Any]) -> ModelPrice:
    """Build a ``ModelPrice`` from an OpenRouter ``pricing`` object.

    OpenRouter gives USD per token as strings. ``-1`` means a dynamic price.
    ``overrides`` holds tiers with ``min_prompt_tokens``. A missing input
    (``prompt``) or output (``completion``) rate is unknown, not zero: the
    price then counts as dynamic, so the meter never prices the model at
    zero.
    """
    base = _openrouter_rates(pricing, 0)
    tiers = [base]
    for tier in pricing.get("overrides") or []:
        merged = {**pricing, **tier}
        tiers.append(_openrouter_rates(merged, int(tier.get("min_prompt_tokens", 0))))
    dynamic = any(t.input < 0 or t.output < 0 for t in tiers)
    return ModelPrice(tuple(tiers), dynamic=dynamic)


# The rate of a missing ``prompt`` or ``completion`` price: below zero, as a
# dynamic price, so that the model has no known price.
_UNKNOWN_RATE = Decimal(-1)


def _openrouter_rates(pricing: Mapping[str, Any], min_tokens: int) -> Rates:
    input_rate = _per_million(pricing.get("prompt"))
    output_rate = _per_million(pricing.get("completion"))
    return Rates(
        input=_UNKNOWN_RATE if input_rate is None else input_rate,
        output=_UNKNOWN_RATE if output_rate is None else output_rate,
        cache_read=_per_million(pricing.get("input_cache_read")),
        cache_write=_per_million(pricing.get("input_cache_write")),
        min_input_tokens=min_tokens,
    )


class PriceTable:
    """Computes costs from token counts. See the module docstring."""

    def __init__(
        self,
        overrides: Mapping[str, Mapping[str, Any]] | None = None,
        openrouter: Mapping[str, Mapping[str, Any]] | None = None,
        openrouter_version: str | None = None,
    ) -> None:
        self._overrides = {
            key: rates_from_override(raw) for key, raw in (overrides or {}).items()
        }
        self._openrouter: dict[str, ModelPrice] = {}
        self._openrouter_version: str | None = None
        self.set_openrouter(openrouter or {}, openrouter_version)

    def set_overrides(self, overrides: Mapping[str, Mapping[str, Any]]) -> None:
        """Replace the override layer (a settings change)."""
        self._overrides = {
            key: rates_from_override(raw) for key, raw in overrides.items()
        }

    def set_openrouter(
        self, prices: Mapping[str, Mapping[str, Any]], version: str | None
    ) -> None:
        """Replace the OpenRouter layer. ``prices`` maps model to pricing."""
        self._openrouter = {
            model: rates_from_openrouter(pricing) for model, pricing in prices.items()
        }
        self._openrouter_version = version

    def openrouter_price(self, model: str) -> ModelPrice | None:
        """The OpenRouter list price of ``model``, or ``None``."""
        return self._openrouter.get(model)

    def _twin_price(self, price_provider: str, model: str) -> ModelPrice | None:
        """The OpenRouter price of the twin of an OpenAI model (layer 4), or
        ``None`` when the twin has no full, fixed price."""
        if price_provider != "openai":
            return None
        price = self._openrouter.get(f"openai/{model}")
        if price is None or price.dynamic:
            return None
        if any(t.input <= 0 or t.output <= 0 for t in price.tiers):
            return None
        return price

    @property
    def openrouter_version(self) -> str | None:
        """The fetch time of the OpenRouter layer, or ``None``."""
        return self._openrouter_version

    def cost(
        self,
        price_provider: str,
        model: str,
        usage: TokenUsage,
        cache: CacheUse | None = None,
        *,
        most: bool = False,
    ) -> PricedCost:
        """Compute the cost of ``usage``. Raise ``PriceUnknownError``. With ``most``, a
        web search with an unknown fee has its highest fee.

        ``cache`` is the cache lifetime of the call. It can change the
        cache-write rate (see the module docstring).
        """
        priced = self._layer_cost(price_provider, model, usage)
        if usage.web_searches:
            fee = (MOST_SEARCH_USD if most else SEARCH_USD).get(price_provider)
            if fee is None:
                msg = f"no price is known for a web search of {price_provider}"
                raise PriceUnknownError(msg)
            priced = replace(priced, usd=priced.usd + usage.web_searches * fee)
        if priced.rates is None or cache is None:
            return priced
        rates = priced.rates.for_cache(cache)
        if rates is priced.rates:
            return priced
        # Replace the cache-write part of the total. genai-prices gives only
        # the total, so the change is a difference, not a new sum.
        base = priced.rates.cache_write_rate
        short = 0
        if cache.lifetime != SHORT_WRITE.lifetime:
            short = min(usage.cache_write_5m_tokens, usage.cache_write_tokens)
        short_rate = priced.rates.for_cache(SHORT_WRITE).cache_write_rate
        delta = (
            (usage.cache_write_tokens - short) * (rates.cache_write_rate - base)
            + short * (short_rate - base)
        ) / MILLION
        return replace(priced, usd=priced.usd + delta, rates=rates)

    def highest(self, price_provider: str, model: str) -> Rates | None:
        """The highest rate of each token type over all tiers and cache lifetimes of
        the model, for a bound of the cost. ``None``: a layer that gives no rates. Raise
        ``PriceUnknownError``."""
        rates = self.tiers(price_provider, model)
        if rates is None:
            return None
        return Rates(
            input=max(r.input for r in rates),
            output=max(r.output for r in rates),
            cache_read=max(r.cache_read_rate for r in rates),
            cache_write=max(r.cache_write_rate for r in rates),
        )

    def tiers(self, price_provider: str, model: str) -> list[Rates] | None:
        """The rates of the model by the size of the input, the normal ones first. Each
        cache write has its highest rate over the cache lifetimes of an override.
        ``None``: a layer that gives no rates. Raise ``PriceUnknownError``."""
        first = self.cost(price_provider, model, TokenUsage(input_tokens=1))
        found = [(0, first)] + [
            (size, self.cost(price_provider, model, TokenUsage(input_tokens=size)))
            for size in sorted(set(first.starts))
            if size > 1
        ]
        tiers = []
        for size, priced in found:
            if priced.rates is None:
                return None
            r = priced.rates
            write = max(
                r.cache_write_rate, *r.cache_write_lifetimes.values(), Decimal(0)
            )
            tiers.append(
                Rates(
                    r.input, r.output, r.cache_read_rate, write, min_input_tokens=size
                )
            )
        return tiers

    def list_price(self, price_provider: str, model: str) -> PricedCost:
        """The price of the model without its override: the one that an
        override replaces. The rates are those of the lowest tier. Raise
        ``PriceUnknownError``."""
        return self._listed_cost(price_provider, model, TokenUsage())

    def _layer_cost(
        self, price_provider: str, model: str, usage: TokenUsage
    ) -> PricedCost:
        override = self._overrides.get(f"{price_provider}:{model}")
        if override is not None:
            rates = override.rates_for(usage)
            return PricedCost(
                rates.cost(usage), "override", rates=rates, starts=override.starts
            )
        return self._listed_cost(price_provider, model, usage)

    def _listed_cost(
        self, price_provider: str, model: str, usage: TokenUsage
    ) -> PricedCost:
        if price_provider == "openrouter" and model in self._openrouter:
            price = self._openrouter[model]
            if price.dynamic:
                msg = f"OpenRouter lists a dynamic price for {model}"
                raise PriceUnknownError(msg)
            rates = price.rates_for(usage)
            return PricedCost(
                rates.cost(usage),
                "openrouter",
                self._openrouter_version,
                rates,
                price.starts,
            )
        try:
            priced = self._genai_prices(price_provider, model, usage)
        except PriceUnknownError:
            twin = self._twin_price(price_provider, model)
            if twin is None:
                raise
        else:
            if price_provider == DECISIONS:
                return self._with_cache_rates(priced, model, usage)
            return priced
        rates = twin.rates_for(usage)
        return PricedCost(
            rates.cost(usage),
            "openrouter-twin",
            self._openrouter_version,
            rates,
            twin.starts,
        )

    def _with_cache_rates(
        self, priced: PricedCost, model: str, usage: TokenUsage
    ) -> PricedCost:
        """The price of a decision with the cache rates of its model (module
        docstring)."""
        try:
            normal = self._genai_prices("openai", model, usage).rates
        except PriceUnknownError:
            normal = None
        rates = priced.rates
        if normal is None or rates is None:
            return priced
        # A later genai-prices can have one of them.
        read, write = rates.cache_read, rates.cache_write
        rates = replace(
            rates,
            cache_read=normal.cache_read if read is None else read,
            cache_write=normal.cache_write if write is None else write,
        )
        return replace(priced, usd=rates.cost(usage), rates=rates)

    def _genai_prices(
        self, price_provider: str, model: str, usage: TokenUsage
    ) -> PricedCost:
        candidates = _genai_candidates(price_provider, model)
        genai_usage = Usage(
            input_tokens=usage.input_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            output_tokens=usage.output_tokens,
        )
        for provider_id, model_ref in candidates:
            try:
                result = calc_price(
                    genai_usage, model_ref=model_ref, provider_id=provider_id
                )
            except LookupError:
                continue
            version = (
                result.auto_update_timestamp.isoformat()
                if result.auto_update_timestamp
                else "snapshot"
            )
            return PricedCost(
                Decimal(result.total_price),
                f"genai-prices:{provider_id}",
                version,
                genai_rates(result.model_price, usage.input_tokens),
                _genai_starts(result.model_price),
            )
        msg = f"no price for {price_provider}:{model}"
        raise PriceUnknownError(msg)


def _genai_candidates(price_provider: str, model: str) -> list[tuple[str, str]]:
    """The provider and model pairs to look up in genai-prices."""
    candidates = [(price_provider, model)]
    if price_provider == "openrouter" and "/" in model:
        # OpenRouter IDs are "<vendor>/<model>". genai-prices often knows
        # the model under the vendor, for example openai embeddings.
        vendor, _, name = model.partition("/")
        candidates.append((vendor, name))
    return candidates


def _genai_tier(value: Any, input_tokens: int) -> Decimal | None:
    """The rate of a genai-prices price at ``input_tokens``.

    genai-prices applies a tier when the input is above its start, and then
    applies it to all tokens.
    """
    if value is None:
        return None
    if isinstance(value, TieredPrices):
        rate = value.base
        for tier in value.tiers:
            if input_tokens > tier.start:
                rate = tier.price
        return Decimal(rate)
    return Decimal(value)


def _genai_starts(model_price: Any) -> tuple[int, ...]:
    """The input sizes where a tier of a genai-prices price starts (``_genai_tier``)."""
    names = ("input_mtok", "output_mtok", "cache_read_mtok", "cache_write_mtok")
    prices = [getattr(model_price, name, None) for name in names]
    tiered = [p for p in prices if isinstance(p, TieredPrices)]
    return tuple(sorted({t.start + 1 for p in tiered for t in p.tiers}))


def genai_rates(model_price: Any, input_tokens: int) -> Rates | None:
    """The token rates of a genai-prices model price, or ``None``."""
    rate = _genai_tier(getattr(model_price, "input_mtok", None), input_tokens)
    if rate is None:
        return None
    return Rates(
        input=rate,
        output=_genai_tier(getattr(model_price, "output_mtok", None), input_tokens)
        or Decimal(0),
        cache_read=_genai_tier(
            getattr(model_price, "cache_read_mtok", None), input_tokens
        ),
        cache_write=_genai_tier(
            getattr(model_price, "cache_write_mtok", None), input_tokens
        ),
    )


def load_openrouter_rows(rows: list[tuple[str, str, str]]) -> dict[str, Any]:
    """Turn ``(model, pricing JSON, fetched_at)`` rows into a price mapping."""
    return {model: json.loads(pricing) for model, pricing, _ in rows}
