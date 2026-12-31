"""Prompt cache lifetimes (task-29): the table, the request forms and prices.

The request tests send each request to the fake provider API and read the
JSON body. No test calls a provider API.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

import pytest
from hagent_app.providers.cache import (
    CacheTable,
    CacheUse,
)
from hagent_app.providers.chat import CHARS_PER_TOKEN
from hagent_app.providers.prices import PriceTable, TokenUsage, to_pusd
from helpers.fake_providers import Reply, fixture, route
from helpers.providers_env import ProvidersEnv
from pydantic_ai import Agent

StartEnv = Callable[..., Awaitable[ProvidersEnv]]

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
    assert CacheTable().supported(provider, model) == lifetimes


def test_refusal_and_resolve() -> None:
    table = CacheTable()
    assert table.refusal("openai", "gpt-6-luna", "12h") is None
    assert table.refusal("openai", "gpt-6-luna", None) is None
    reason = table.refusal("openai", "gpt-6-luna", "24h")
    assert reason is not None
    assert "does not support the cache lifetime 24 hours" in reason
    assert "30 minutes, 12 hours" in reason
    reason = table.refusal("openai", "unknown-model", "12h")
    assert reason is not None
    assert "has no cache lifetime choice" in reason

    # A supported lifetime is sent, with its write multiplier.
    assert table.resolve("openai", "gpt-6-luna", "12h") == CacheUse(
        "12h", True, Decimal("2.5")
    )
    # An unsupported or empty lifetime gives the known provider default.
    assert table.resolve("openai", "gpt-6-luna", "1h") == CacheUse("30m", False)
    assert table.resolve("openai", "gpt-6-luna", None) == CacheUse("30m", False)
    # Anthropic caches at 5m only at cache markers.
    assert table.resolve("openrouter", "anthropic/claude-sonnet-4.6", None) == (
        CacheUse("5m", False, needs_markers=True)
    )
    # No known default, or no entry: nothing.
    assert table.resolve("openai", "gpt-5-mini", None) is None
    assert table.resolve("openai", "unknown-model", "12h") is None


# -------------------------------------------------------- request forms


def _cache_fields(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if "cache" in k}


def _ttls(value: Any) -> list[str | None]:
    """Every cache_control in a request body, as its ttl."""
    found: list[str | None] = []
    if isinstance(value, dict):
        if "cache_control" in value:
            found.append(value["cache_control"].get("ttl"))
        for v in value.values():
            found += _ttls(v)
    elif isinstance(value, list):
        for v in value:
            found += _ttls(v)
    return found


def _openrouter_body() -> dict[str, Any]:
    body: dict[str, Any] = fixture("chat-openrouter")["response"]
    body.setdefault("provider", "Test")
    return body


async def _send(
    env: ProvidersEnv,
    provider: str,
    model: str,
    lifetime: str | None,
) -> dict[str, Any]:
    if provider == "openai":
        env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    else:
        env.fake.reply(
            route("openrouter", "/chat/completions"),
            Reply(json_body=_openrouter_body()),
        )
    metered = env.component.chat_model(
        provider,  # type: ignore[arg-type]
        model,
        agent_id="a1",
        cache_lifetime=lifetime,
    )
    agent = Agent(metered, instructions="Answer in one word.")
    await agent.run("Name a primary colour.")
    body = env.fake.seen[-1].body
    assert isinstance(body, dict)
    return body


async def test_openrouter_anthropic_sends_cache_control_ttl(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    body = await _send(env, "openrouter", "anthropic/claude-sonnet-4.6", "1h")
    ttls = _ttls(body)
    assert ttls
    assert set(ttls) == {"1h"}
    assert _cache_fields(body) == {}
    body = await _send(env, "openrouter", "anthropic/claude-sonnet-4.6", "5m")
    assert set(_ttls(body)) == {"5m"}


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


# ------------------------------------------------------------- meter


async def test_meter_records_lifetime_and_write_rate(providers_env: StartEnv) -> None:
    env = await providers_env(price_overrides={"openai:gpt-6-luna": OVERRIDE})
    body = fixture("chat-openai")["response"]
    usage = body["usage"]
    usage["input_tokens"] = 7000
    usage["input_tokens_details"]["cached_tokens"] = 2000
    usage["input_tokens_details"]["cache_write_tokens"] = 4000
    usage["output_tokens"] = 100
    env.fake.reply(route("openai", "/responses"), Reply(json_body=body))
    model = env.component.chat_model(
        "openai", "gpt-6-luna", agent_id="a1", cache_lifetime="12h"
    )
    await Agent(model, instructions="Answer.").run("Hi")
    [row] = await env.calls()
    assert row["cache_lifetime"] == "12h"
    assert row["cache_lifetime_sent"] == 1
    assert row["cache_write_tokens"] == 4000
    assert row["cache_write_rate_pusd"] == to_pusd(5)
    assert row["cost_source"] == "price_table"
    expected = to_pusd(Decimal(1000 * 2 + 2000 * 0.2 + 4000 * 5 + 100 * 8) / 10**6)
    assert row["cost_pusd"] == expected


@pytest.mark.parametrize(("lifetime", "write_rate"), [("12h", 5), ("30m", 2.5)])
async def test_reservation_prices_the_input_as_cache_writes(
    providers_env: StartEnv, lifetime: str, write_rate: float
) -> None:
    # TASK-163: on a cold cache the whole prompt is a cache write. A 12h
    # write costs 2.5x input, so a reservation at the input rate is too low.
    env = await providers_env(
        price_overrides={"openai:gpt-6-luna": OVERRIDE},
        agent_daily_budget_usd=100.0,
        installation_daily_budget_usd=100.0,
    )
    env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    model = env.component.chat_model(
        "openai", "gpt-6-luna", agent_id="a1", cache_lifetime=lifetime
    )
    window = model.context_window
    assert window is not None
    # A prompt of more estimated tokens than the window: the input is the
    # window.
    await Agent(model).run("x" * (window * CHARS_PER_TOKEN * 2))
    [row] = await env.calls()
    expected = to_pusd(Decimal(window * write_rate + 4096 * 8) / 10**6)
    assert row["reserved_pusd"] == expected
    # At least the write multiplier times the input at the input rate.
    assert row["reserved_pusd"] >= to_pusd(
        Decimal(window) * 2 * Decimal(write_rate / 2) / 10**6
    )


# ------------------------------------------------- with the Caching capability
