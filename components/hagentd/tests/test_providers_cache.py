"""Prompt cache lifetimes (task-29): the table and the prices.""" ""

from __future__ import annotations

from decimal import Decimal

import pytest
from hagent_app.providers.cache import (
    CacheTable,
    CacheUse,
)
from hagent_app.providers.prices import PriceTable, TokenUsage

# ------------------------------------------------------------------ table


@pytest.mark.parametrize(
    ("provider", "model", "lifetimes"),
    [
        # A new model of a known family needs no code change (TASK-156).
        ("openai", "gpt-6.2-sol", ("30m", "12h")),
        ("openai", "gpt-6.9", ("30m", "12h")),
        ("openai", "gpt-7-nova", ("30m", "12h")),
        ("openai", "gpt-6.3-sol-2027-01-01", ("30m", "12h")),
        # The version is compared as integers: 5.10 is after 5.6.
        ("openai", "gpt-5.10", ("30m", "12h")),
        ("openai", "gpt-5.6-sol", ("30m", "12h")),
        ("openai", "gpt-5.4-mini", ("in_memory", "24h")),
        ("openai", "gpt-5", ("in_memory", "24h")),
        ("openai", "gpt-5.5-mini", ("24h",)),
        ("openai", "gpt-4.1", ()),
        # Only known shapes of an ID (TASK-156 review S3): the base model,
        # the sizes, a one-word tier of GPT-5.6 and later, and a date.
        ("openai", "gpt-6-luna-mini", ("30m", "12h")),
        ("openai", "gpt-6.2-sol-2027-01-01", ("30m", "12h")),
        ("openai", "gpt-5-mini-2025-08-07", ("in_memory", "24h")),
        ("openai", "gpt-5.5-pro", ()),
        ("openai", "gpt-5-pro", ()),
        ("openai", "gpt-5-search-api", ()),
        ("openai", "gpt-5-chat-latest", ()),
        ("openai", "gpt-5-codex", ()),
        ("openai", "gpt-5.1-codex-mini", ()),
        ("openai", "gpt-5.5-cyber", ()),
        ("openai", "gpt-6-cyber", ()),
        ("openai", "gpt-6.2-sol-pro", ()),
        ("openai", "gpt-6.2-sol-search-preview", ()),
        ("openai", "gpt-6-audio", ()),
        ("openai", "gpt-6-image-mini", ()),
        # A tier before GPT-5.6 is not a known shape.
        ("openai", "gpt-5.4-sol", ()),
        ("openrouter", "openai/gpt-5.6-sol-pro:batch", ()),
        ("openai", "o3", ()),
        ("openai", "gpt-6-realtime", ()),
        ("openai", "text-embedding-3-small", ()),
        ("openrouter", "openai/gpt-6.2-sol", ("30m", "12h")),
        ("openrouter", "openai/gpt-6-sol:free", ("30m", "12h")),
        ("openrouter", "openai/gpt-5-mini", ()),
        ("openrouter", "anthropic/claude-opus-5.5", ("5m", "1h")),
        ("openrouter", "anthropic/claude-sonnet-9", ("5m", "1h")),
        ("openrouter", "anthropic/claude-3-haiku", ("5m", "1h")),
        ("openrouter", "anthropic/claude-3.5-sonnet:beta", ("5m", "1h")),
        # Claude before 3 takes no cache_control (review N2).
        ("openrouter", "anthropic/claude-2", ()),
        ("openrouter", "anthropic/claude-2.1", ()),
        ("openrouter", "anthropic/claude-instant-1", ()),
        ("openrouter", "meta-llama/llama-4", ()),
    ],
)
def test_family_rules(provider: str, model: str, lifetimes: tuple[str, ...]) -> None:
    entry = CacheTable().entry(provider, model)
    assert (() if entry is None else tuple(entry.lifetimes)) == lifetimes


def test_resolve() -> None:
    table = CacheTable()
    # A supported lifetime is sent, with its write multiplier.
    assert table.resolve("openai", "gpt-6-luna", "12h") == CacheUse(
        "12h", True, Decimal("2.5")
    )
    # An unsupported or empty lifetime gives the known provider default.
    assert table.resolve("openai", "gpt-6-luna", "1h") == CacheUse("30m", False)
    assert table.resolve("openai", "gpt-6-luna", None) == CacheUse("30m", False)
    # No known default, or no entry: nothing.
    assert table.resolve("openai", "gpt-5-mini", None) is None
    assert table.resolve("openai", "unknown-model", "12h") is None


# ------------------------------------------------------------ prices


def _usage() -> TokenUsage:
    # 1,000 uncached input, 2,000 cache read, 4,000 cache write, 100 output.
    return TokenUsage(
        input_tokens=7000,
        cache_read_tokens=2000,
        cache_write_tokens=4000,
        output_tokens=100,
    )


OVERRIDE = {"input": 2.0, "output": 8.0, "cache_read": 0.2, "cache_write": 2.5}


@pytest.mark.parametrize(
    ("cache", "write_rate"),
    [
        # No lifetime known, or the provider default: the layer rate.
        (None, Decimal("2.5")),
        (CacheUse("30m", False), Decimal("2.5")),
        # A sent lifetime: input x multiplier.
        (CacheUse("30m", True, Decimal("1.25")), Decimal("2.5")),
        (CacheUse("12h", True, Decimal("2.5")), Decimal("5.0")),
        (CacheUse("5m", True, Decimal("1.25")), Decimal("2.5")),
        (CacheUse("1h", True, Decimal(2)), Decimal("4.0")),
        (CacheUse("24h", True, Decimal(1)), Decimal("2.0")),
    ],
)
def test_cache_write_cost_for_each_lifetime(
    cache: CacheUse | None, write_rate: Decimal
) -> None:
    table = PriceTable({"openai:m": OVERRIDE})
    priced = table.cost("openai", "m", _usage(), cache)
    expected = (
        1000 * Decimal(2) + 2000 * Decimal("0.2") + 4000 * write_rate + 100 * 8
    ) / 1_000_000
    assert priced.usd == expected
    assert priced.rates is not None
    assert priced.rates.cache_write_rate == write_rate


def test_the_rates_of_an_anthropic_cache_write() -> None:
    prices = PriceTable({})
    table = CacheTable()
    model = "claude-opus-5-5"
    write = TokenUsage(input_tokens=1_000_000, cache_write_tokens=1_000_000)
    rates = prices.cost("anthropic", model, TokenUsage()).rates
    assert rates is not None
    for lifetime, multiplier in (("5m", Decimal("1.25")), ("1h", Decimal(2))):
        use = table.resolve("anthropic", model, lifetime)
        cost = prices.cost("anthropic", model, write, use).usd
        assert cost == rates.input * multiplier
