"""The model catalogue (TASK-156): sources, refresh, fallbacks and routes.

No test uses the network: the OpenRouter lists come from the fake provider
API, and genai-prices and the Pydantic AI profiles are installed data.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from hagent_app.providers import PriceTable, PriceUnknownError, TokenUsage
from hagent_app.providers.catalogue import ModelCatalogue
from hagent_app.providers.openrouter_prices import (
    ListFacts,
)
from hagent_app.providers.refresh import ModelListRefresher
from helpers.fake_providers import OPENROUTER_BASE, Reply, route
from helpers.providers_env import ProvidersEnv

StartEnv = Callable[..., Awaitable[ProvidersEnv]]

PRICED = {"prompt": "0.000002", "completion": "0.00001"}


def _chat_list(*models: dict[str, Any]) -> dict[str, Any]:
    return {"data": list(models)}


def _model(model_id: str, **extra: Any) -> dict[str, Any]:
    return {"id": model_id, "pricing": PRICED, **extra}


def _reply_lists(env: ProvidersEnv, *models: dict[str, Any]) -> None:
    env.fake.reply(route("openrouter", "/models"), Reply(json_body=_chat_list(*models)))


# ------------------------------------------------------------------ rules


# ---------------------------------------------------------------- sources


def test_openrouter_list_adds_models_and_wins() -> None:
    prices = PriceTable(
        openrouter={"newvendor/new-model": PRICED, "openai/gpt-9-test": PRICED},
        openrouter_version="2026-12-05T00:00:00+00:00",
    )
    catalogue = ModelCatalogue(prices)
    catalogue.set_openrouter(
        {
            "newvendor/new-model": ListFacts(64_000, False, "2026-12-01T00:00:00"),
            "openai/gpt-9-test": ListFacts(500_000, True, "2026-12-02T00:00:00"),
        }
    )
    entry = catalogue.get("openrouter", "newvendor/new-model")
    assert entry is not None
    assert entry.sources == ("openrouter",)
    assert entry.context_window == 64_000
    assert entry.reasoning is False
    assert entry.first_seen == "2026-12-01T00:00:00"
    assert entry.rates is not None
    assert entry.rates.input == Decimal(2)
    assert entry.rates.output == Decimal(10)
    # An OpenAI model that genai-prices does not list gets its window from
    # its OpenRouter twin.
    assert catalogue.get("openai", "gpt-9-test") is None
    assert catalogue.context_window("openai", "gpt-9-test") == 500_000
    data = catalogue.sources_data()
    assert data["openrouter"]["refreshed_at"] == "2026-12-05T00:00:00+00:00"
    assert data["genai_prices"]["snapshot"]


# ------------------------------------------------------------------ prices


@pytest.mark.parametrize(
    "pricing",
    [
        {"prompt": "0", "completion": "0"},
        {"prompt": "0.000002"},
        {"prompt": "-1", "completion": "-1"},
    ],
)
def test_twin_price_never_makes_an_unknown_price_free(pricing: dict[str, str]) -> None:
    prices = PriceTable(
        openrouter={"openai/gpt-9-test": pricing}, openrouter_version="v"
    )
    with pytest.raises(PriceUnknownError):
        prices.cost("openai", "gpt-9-test", TokenUsage(input_tokens=1000))


# --------------------------------------------------------- context window


# ----------------------------------------------------------------- refresh


async def test_refresh_stores_facts_and_keeps_first_seen(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    _reply_lists(
        env,
        _model(
            "newvendor/a",
            context_length=128_000,
            supported_parameters=["reasoning", "tools"],
            top_provider={"max_completion_tokens": 9000},
            created=1798207066,
        ),
        _model("newvendor/b", supported_parameters=["tools"]),
        _model("newvendor/pic", architecture={"output_modalities": ["image"]}),
    )
    now = datetime(2026, 12, 5, 1, 0, tzinfo=UTC)
    clock = [now]
    prices = env.component.meter.prices
    catalogue = ModelCatalogue(prices)
    async with env.fake.client() as client:
        refresher = ModelListRefresher(
            env.db, prices, catalogue, OPENROUTER_BASE, client, clock=lambda: clock[0]
        )
        assert await refresher.refresh_if_stale() is True
        a = catalogue.get("openrouter", "newvendor/a")
        assert a is not None
        assert a.context_window == 128_000
        assert a.reasoning is True
        assert a.first_seen == now.isoformat()
        assert catalogue.max_output("newvendor/a") == 9000
        assert catalogue.max_output("newvendor/b") is None
        assert catalogue.released("openrouter", "newvendor/a") == "2026-12-25"
        assert catalogue.released("openrouter", "newvendor/b") is None
        b = catalogue.get("openrouter", "newvendor/b")
        assert b is not None
        assert b.reasoning is False
        # The second refresh keeps the first-seen time; a model that leaves
        # the list leaves the catalogue.
        _reply_lists(env, _model("newvendor/a", context_length=256_000))
        clock[0] = now + timedelta(days=2)
        assert await refresher.refresh_if_stale() is True
        a = catalogue.get("openrouter", "newvendor/a")
        assert a is not None
        assert a.first_seen == now.isoformat()
        assert a.context_window == 256_000
        assert catalogue.get("openrouter", "newvendor/b") is None
    # One fetch per refresh: the prices and the catalogue share it.
    assert [s.url.rsplit("/api/v1", 1)[1] for s in env.fake.seen] == [
        "/models",
    ] * 2


async def test_failed_refresh_keeps_the_stored_copy(providers_env: StartEnv) -> None:
    env = await providers_env()
    _reply_lists(env, _model("newvendor/a", context_length=128_000))
    prices = env.component.meter.prices
    catalogue = ModelCatalogue(prices)
    async with env.fake.client() as client:
        refresher = ModelListRefresher(
            env.db, prices, catalogue, OPENROUTER_BASE, client
        )
        assert await refresher.refresh_safely() is True
        env.fake.reply(route("openrouter", "/models"), Reply(status=500, json_body={}))
        assert await refresher.refresh_safely() is False
        assert catalogue.error is not None
        assert "500" in catalogue.error
        assert catalogue.get("openrouter", "newvendor/a") is not None
        _reply_lists(env, _model("newvendor/a"))
        assert await refresher.refresh_safely() is True
        assert catalogue.error is None


# ------------------------------------------------------------------ routes


# ------------------------------------------------------- review fixes


@pytest.mark.parametrize(
    "pricing",
    [
        {"prompt": "0.000002"},
        {"completion": "0.00001"},
        {},
    ],
)
def test_a_missing_openrouter_rate_is_unknown_not_free(
    pricing: dict[str, str],
) -> None:
    """TASK-156 review N5: a direct OpenRouter model with no input or output
    rate has no known price, so it never costs zero."""
    prices = PriceTable(openrouter={"vendor/m": pricing}, openrouter_version="v")
    with pytest.raises(PriceUnknownError):
        prices.cost("openrouter", "vendor/m", TokenUsage(input_tokens=1000))
    # A rate of zero that the list states is a real price (a free model).
    free = PriceTable(
        openrouter={"vendor/m": {"prompt": "0", "completion": "0"}},
        openrouter_version="v",
    )
    assert free.cost("openrouter", "vendor/m", TokenUsage(input_tokens=1000)).usd == 0


# ------------------------------------------------- sort and key (TASK-226/229)
