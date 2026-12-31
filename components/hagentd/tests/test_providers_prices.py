"""Price table and OpenRouter price refresh tests."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from hagent_app.providers import PriceTable, PriceUnknownError, TokenUsage
from hagent_app.providers.catalogue import ModelCatalogue
from hagent_app.providers.openrouter_prices import load_stored
from hagent_app.providers.prices import Rates, from_pusd, to_pusd
from hagent_app.providers.refresh import ModelListRefresher
from helpers.fake_providers import OPENROUTER_BASE, OPENROUTER_KEY, Reply, route
from helpers.providers_env import ProvidersEnv

StartEnv = Callable[..., Awaitable[ProvidersEnv]]

TIERED = {
    "prompt": "0.000001",
    "completion": "0.000005",
    "input_cache_read": "0.00000005",
    "input_cache_write": "0.00000125",
    "overrides": [
        {
            "min_prompt_tokens": 272000,
            "prompt": "0.000002",
            "completion": "0.0000075",
            "input_cache_read": "0.0000001",
            "input_cache_write": "0.0000025",
        }
    ],
}


def test_pico_usd_round_trip() -> None:
    assert to_pusd(Decimal("0.000000042")) == 42_000
    assert to_pusd(0.5) == 500_000_000_000
    assert from_pusd(42_000) == Decimal("0.000000042")


def test_genai_prices_layer_with_cache_tokens() -> None:
    table = PriceTable()
    # Observed upstream cost of a cached gpt-4o-mini call (task-3).
    usage = TokenUsage(input_tokens=2571, cache_read_tokens=2432, output_tokens=1)
    cost = table.cost("openai", "gpt-4o-mini", usage)
    assert cost.usd == Decimal("0.00020385")
    assert cost.source == "genai-prices:openai"
    assert cost.version == "snapshot"


def test_openrouter_vendor_fallback_to_genai_prices() -> None:
    table = PriceTable()
    cost = table.cost(
        "openrouter", "openai/text-embedding-3-small", TokenUsage(input_tokens=14)
    )
    assert cost.usd == Decimal("2.8e-7")
    assert cost.source == "genai-prices:openai"


def test_override_wins_over_every_layer() -> None:
    table = PriceTable(
        overrides={"openai-decisions:gpt-6-luna": {"input": 0.1, "cache_read": 0.01}},
        openrouter={"openai/gpt-6-luna": TIERED},
    )
    usage = TokenUsage(input_tokens=2000, cache_read_tokens=1000)
    cost = table.cost("openai-decisions", "gpt-6-luna", usage)
    assert cost.source == "override"
    assert cost.usd == Decimal("0.00011")
    with pytest.raises(ValueError, match="price override"):
        PriceTable(overrides={"openai:x": {"inputs": 1}})


def test_openrouter_layer_tiers_and_cache_rates() -> None:
    table = PriceTable(openrouter={"vendor/tiered": TIERED}, openrouter_version="v1")
    small = TokenUsage(input_tokens=1000, cache_write_tokens=600, output_tokens=10)
    cost = table.cost("openrouter", "vendor/tiered", small)
    assert cost.source == "openrouter"
    assert cost.version == "v1"
    assert cost.usd == Decimal("0.0004") + Decimal("0.00075") + Decimal("0.00005")
    big = TokenUsage(input_tokens=300_000)
    assert table.cost("openrouter", "vendor/tiered", big).usd == Decimal("0.6")


def test_dynamic_and_unknown_prices_raise() -> None:
    table = PriceTable(
        openrouter={"typesafe/jev-router": {"prompt": "-1", "completion": "-1"}}
    )
    with pytest.raises(PriceUnknownError, match="dynamic"):
        table.cost("openrouter", "typesafe/jev-router", TokenUsage(input_tokens=1))
    with pytest.raises(PriceUnknownError, match="no price"):
        table.cost("openai", "no-such-model", TokenUsage(input_tokens=1))


def _models(entries: dict[str, Any]) -> dict[str, Any]:
    top = {"max_completion_tokens": 8000}
    return {
        "data": [
            {"id": k, "pricing": v, "top_provider": top, "created": 1798207066}
            for k, v in entries.items()
        ]
    }


async def test_refresh_stores_prices_and_updates_table(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    env.fake.reply(
        route("openrouter", "/models"),
        Reply(json_body=_models({"vendor/tiered": TIERED})),
    )
    now = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
    clock_value = [now]
    prices = env.component.meter.prices
    async with env.fake.client() as client:
        refresher = ModelListRefresher(
            env.db,
            prices,
            ModelCatalogue(prices),
            OPENROUTER_BASE,
            client,
            clock=lambda: clock_value[0],
        )
        assert await refresher.refresh_if_stale() is True
        assert prices.openrouter_version == now.isoformat()
        cost = prices.cost("openrouter", "vendor/tiered", TokenUsage(input_tokens=1000))
        assert cost.usd > 0
        assert cost.source == "openrouter"
        # Within one day the stored copy is fresh.
        clock_value[0] = now + timedelta(hours=23)
        assert await refresher.refresh_if_stale() is False
        clock_value[0] = now + timedelta(hours=25)
        assert await refresher.refresh_if_stale() is True
    # The price lists are public: the refresh sends no API key.
    assert len(env.fake.seen) == 2
    for seen in env.fake.seen:
        assert "authorization" not in seen.headers
        assert OPENROUTER_KEY not in str(seen.headers)


async def test_refresh_rejects_empty_lists(providers_env: StartEnv) -> None:
    env = await providers_env()
    env.fake.reply(route("openrouter", "/models"), Reply(json_body={"data": []}))
    async with env.fake.client() as client:
        prices = env.component.meter.prices
        refresher = ModelListRefresher(
            env.db, prices, ModelCatalogue(prices), OPENROUTER_BASE, client
        )
        with pytest.raises(ValueError, match="empty"):
            await refresher.refresh()


async def test_refresh_http_error_raises(providers_env: StartEnv) -> None:
    env = await providers_env()
    env.fake.reply(route("openrouter", "/models"), Reply(status=500, json_body={}))
    async with env.fake.client() as client:
        prices = env.component.meter.prices
        refresher = ModelListRefresher(
            env.db, prices, ModelCatalogue(prices), OPENROUTER_BASE, client
        )
        with pytest.raises(httpx2.HTTPStatusError):
            await refresher.refresh()


def _type_costs(rates: Rates, usage: TokenUsage) -> Decimal:
    """The cost from the rates of each token type, in USD."""
    return (
        usage.uncached_input_tokens * rates.input
        + usage.cache_read_tokens * rates.cache_read_rate
        + usage.cache_write_tokens * rates.cache_write_rate
        + usage.output_tokens * rates.output
    ) / 1_000_000


@pytest.mark.parametrize(
    ("provider", "model", "input_tokens"),
    [
        ("openai", "gpt-5-mini", 1_000_000),
        # A tiered price: the tier applies above 200,000 input tokens.
        ("anthropic", "claude-sonnet-4-5", 150_000),
        ("anthropic", "claude-sonnet-4-5", 1_000_000),
    ],
)
def test_genai_prices_give_the_rates_of_the_tier(
    provider: str, model: str, input_tokens: int
) -> None:
    usage = TokenUsage(
        input_tokens=input_tokens,
        cache_read_tokens=input_tokens // 4,
        cache_write_tokens=input_tokens // 4,
        output_tokens=1000,
    )
    priced = PriceTable().cost(provider, model, usage)
    assert priced.rates is not None
    assert _type_costs(priced.rates, usage) == pytest.approx(priced.usd)


def test_sonnet_tier_rates() -> None:
    table = PriceTable()
    low = table.cost("anthropic", "claude-sonnet-4-5", TokenUsage(input_tokens=10))
    high = table.cost(
        "anthropic", "claude-sonnet-4-5", TokenUsage(input_tokens=300_000)
    )
    assert low.rates is not None and high.rates is not None
    assert (low.rates.input, high.rates.input) == (Decimal(3), Decimal(6))


def test_override_and_openrouter_give_their_rates() -> None:
    table = PriceTable(
        overrides={"openai:m": {"input": 1, "output": 4}},
        openrouter={
            "v/m": {
                "prompt": "0.000001",
                "completion": "0.000002",
                "input_cache_read": "0.0000001",
                "overrides": [{"min_prompt_tokens": 1000, "prompt": "0.000003"}],
            }
        },
    )
    override = table.cost("openai", "m", TokenUsage(input_tokens=5))
    assert override.rates is not None
    assert override.rates.cache_read_rate == Decimal(1)
    small = table.cost("openrouter", "v/m", TokenUsage(input_tokens=10))
    big = table.cost("openrouter", "v/m", TokenUsage(input_tokens=1000))
    assert small.rates is not None and big.rates is not None
    assert small.rates.input == Decimal(1)
    assert small.rates.cache_read == Decimal("0.1")
    assert big.rates.input == Decimal(3)


def test_uncached_input_never_goes_below_zero() -> None:
    usage = TokenUsage(input_tokens=10, cache_read_tokens=8, cache_write_tokens=5)
    assert usage.uncached_input_tokens == 0
    assert TokenUsage(input_tokens=10, cache_read_tokens=4).uncached_input_tokens == 6


async def test_a_stored_embedding_price_is_not_read(
    providers_env: StartEnv,
) -> None:
    """TASK-255.5: the store of an older release still has the prices of
    embedding models until the next refresh. The app makes no embedding
    call, so it reads only the chat models."""
    env = await providers_env()

    def run(conn: Any) -> None:
        conn.execute(
            "INSERT INTO openrouter_prices (model, kind, pricing, fetched_at)"
            " VALUES ('vendor/embed', 'embedding', ?, 'v'),"
            " ('vendor/chat', 'chat', ?, 'v')",
            (json.dumps({"prompt": "0.00000002"}), json.dumps({"prompt": "0.000002"})),
        )

    await env.db.run(run)
    stored, _ = await load_stored(env.db)
    prices = PriceTable(openrouter=stored, openrouter_version="v")
    assert set(stored) == {"vendor/chat"}
    with pytest.raises(PriceUnknownError):
        prices.cost("openrouter", "vendor/chat", TokenUsage(input_tokens=1000))


def test_the_highest_price_covers_each_tier() -> None:
    """A program holds its cost limit with it, so a large input must fit too."""
    table = PriceTable()
    model = "claude-sonnet-4-5"
    highest = table.highest("anthropic", model)
    assert highest is not None
    for tokens in (1, 199_999, 200_001, 210_000, 900_000):
        usage = TokenUsage(
            input_tokens=tokens, cache_read_tokens=tokens // 3, output_tokens=5000
        )
        assert highest.cost(usage) >= table.cost("anthropic", model, usage).usd
    large = TokenUsage(input_tokens=210_000)
    assert highest.cost(large) == Decimal("1.26")


def test_the_highest_price_covers_each_cache_lifetime() -> None:
    price = {"input": 2.0, "output": 8.0, "cache_read": 0.5, "cache_write": 2.5}
    lifetimes = {"cache_write_lifetimes": {"1h": 10.0}}
    table = PriceTable(overrides={"openai:gpt-5": {**price, **lifetimes}})
    highest = table.highest("openai", "gpt-5")
    assert highest is not None
    assert highest.cache_write == Decimal(10)


def test_the_highest_price_of_openrouter_covers_its_overrides() -> None:
    pricing = {"prompt": "0.000001", "completion": "0.000002"}
    tier = {"min_prompt_tokens": 1000, "prompt": "0.000004"}
    table = PriceTable()
    table.set_openrouter({"a/b": {**pricing, "overrides": [tier]}}, "v1")
    highest = table.highest("openrouter", "a/b")
    assert highest is not None
    assert (highest.input, highest.output) == (Decimal(4), Decimal(2))
