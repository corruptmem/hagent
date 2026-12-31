"""The model catalogue (TASK-156): sources, refresh, fallbacks and routes.

No test uses the network: the OpenRouter lists come from the fake provider
API, and genai-prices and the Pydantic AI profiles are installed data.
"""

from __future__ import annotations

import copy
import json
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aiohttp.test_utils import make_mocked_request
from genai_prices.data_snapshot import get_snapshot
from hagent_app.http.errors import ApiError
from hagent_app.providers import PriceTable, PriceUnknownError, TokenUsage
from hagent_app.providers.api import CatalogueApi
from hagent_app.providers.cache import CacheTable
from hagent_app.providers.catalogue import ModelCatalogue
from hagent_app.providers.families import chat_capable, twin
from hagent_app.providers.openrouter_prices import (
    ListFacts,
    load_facts,
    parse_list_facts,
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


@pytest.mark.parametrize(
    ("model", "chat"),
    [
        ("gpt-6.2-sol", True),
        ("gpt-5-mini", True),
        ("o3", True),
        ("chatgpt-4o-latest", True),
        ("text-embedding-3-small", False),
        ("tts-1", False),
        ("whisper-1", False),
        ("dall-e-3", False),
        ("gpt-image-1", False),
        ("omni-moderation-latest", False),
        ("gpt-6-realtime", False),
        ("gpt-4o-audio-preview", False),
        ("gpt-4o-transcribe", False),
        ("gpt-3.5-turbo-instruct", False),
    ],
)
def test_chat_capable_is_a_pattern_rule(model: str, chat: bool) -> None:
    assert chat_capable(model) is chat


def test_twin() -> None:
    assert twin("openai", "gpt-6-sol") == ("openrouter", "openai/gpt-6-sol")
    assert twin("openrouter", "openai/gpt-6-sol") == ("openai", "gpt-6-sol")
    assert twin("openrouter", "anthropic/claude-opus-5") is None


# ---------------------------------------------------------------- sources


def test_genai_prices_and_profiles_feed_the_catalogue() -> None:
    catalogue = ModelCatalogue(PriceTable())
    entry = catalogue.get("openai", "gpt-6.2-sol")
    assert entry is not None
    assert entry.sources == ("genai-prices",)
    assert entry.context_window is not None
    assert entry.rates is not None
    assert entry.rates.input > 0
    # The Pydantic AI profile gives the reasoning support and efforts.
    assert entry.reasoning is True
    assert "high" in entry.reasoning_efforts
    # The catalogue keeps only chat models.
    assert all(chat_capable(e.model) for e in catalogue.entries("openai"))
    assert catalogue.get("openai", "text-embedding-3-small") is None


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


def test_cache_table_lists_catalogue_models_by_rule() -> None:
    catalogue = ModelCatalogue(PriceTable())
    table = CacheTable(catalogue=catalogue)
    models = table.to_data()["models"]
    assert "openai:gpt-6.2-sol" in models
    assert "openrouter:anthropic/claude-sonnet-4.6" in models
    assert "openai:gpt-4.1" not in models
    # A rule applies only to a catalogue model (TASK-156 AC #2, review S3).
    assert table.supported("openai", "gpt-6.9-unlisted") == ()


# ------------------------------------------------------------------ prices


def test_openai_price_falls_back_to_the_openrouter_twin() -> None:
    prices = PriceTable(
        openrouter={"openai/gpt-9-test": PRICED}, openrouter_version="v"
    )
    cost = prices.cost("openai", "gpt-9-test", TokenUsage(input_tokens=1_000_000))
    assert cost.usd == Decimal(2)
    assert cost.source == "openrouter-twin"
    # genai-prices still wins for a model that it knows.
    known = prices.cost("openai", "gpt-5-mini", TokenUsage(input_tokens=1_000_000))
    assert known.source.startswith("genai-prices")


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


def test_twin_price_is_only_for_openai_chat() -> None:
    prices = PriceTable(
        openrouter={"openai/gpt-9-test": PRICED}, openrouter_version="v"
    )
    with pytest.raises(PriceUnknownError):
        prices.cost("openai-decisions", "gpt-9-test", TokenUsage(input_tokens=1000))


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


async def test_stored_facts_load(providers_env: StartEnv) -> None:
    env = await providers_env()

    def run(conn: Any) -> None:
        conn.execute(
            "INSERT INTO openrouter_prices (model, kind, pricing, fetched_at,"
            " context_length, reasoning, first_seen, max_output, released,"
            " expires) VALUES ('newvendor/a', 'chat', ?, 'v', 99000, 1, 'then', 9000,"
            " '2026-12-25', '2027-01-04')",
            (json.dumps(PRICED),),
        )

    await env.db.run(run)
    facts = await load_facts(env.db)
    assert facts == {
        "newvendor/a": ListFacts(99000, True, "then", 9000, "2026-12-25", "2027-01-04")
    }


async def test_a_list_of_an_older_release_is_stale(providers_env: StartEnv) -> None:
    """It lacks the limits or the dates, so the app does not wait for the next day."""
    env = await providers_env()
    now = datetime(2026, 12, 30, 1, 0, tzinfo=UTC)
    prices = env.component.meter.prices
    catalogue = ModelCatalogue(prices)
    top = {"max_completion_tokens": 9000}
    async with env.fake.client() as client:
        refresher = ModelListRefresher(
            env.db, prices, catalogue, OPENROUTER_BASE, client, clock=lambda: now
        )
        listed = _model("newvendor/a", top_provider=top, created=1798207066)
        _reply_lists(env, listed)
        assert await refresher.refresh_if_stale() is True
        assert await refresher.refresh_if_stale() is False
        for old in (
            ListFacts(max_output=9000),
            ListFacts(released="2026-12-25"),
        ):
            catalogue.set_openrouter({"newvendor/a": old})
            assert await refresher.refresh_if_stale() is True


@pytest.mark.parametrize(
    ("created", "ends", "released", "expires"),
    [
        (1798207066, "2027-01-04", "2026-12-25", "2027-01-04"),
        (1798207066, "2027-01-04T10:00:00Z", "2026-12-25", "2027-01-04"),
        (None, None, None, None),
        ("x", 7, None, None),
        (10**30, "soon", None, None),
        (True, "", None, None),
    ],
)
def test_the_dates_of_a_list(
    created: Any, ends: Any, released: str | None, expires: str | None
) -> None:
    item = {"id": "v/a", "created": created, "expiration_date": ends}
    fact = parse_list_facts({"data": [item]})["v/a"]
    assert (fact.released, fact.expires) == (released, expires)


def test_the_release_date_and_the_end_of_a_model() -> None:
    catalogue = ModelCatalogue()
    # With no list, the app knows no date and no end at OpenRouter.
    assert catalogue.released("openai", "gpt-6-luna") is None
    assert not catalogue.retired("openrouter", "v/gone")
    catalogue.set_openrouter(
        {
            "openai/gpt-6-luna": ListFacts(released="2026-09-22"),
            "anthropic/claude-opus-5.5": ListFacts(released="2026-09-21"),
            "anthropic/claude-3.5-haiku": ListFacts(released="2024-11-04"),
            "anthropic/claude-sonnet-4": ListFacts(released="2025-05-22"),
            "v/ends": ListFacts(expires="2020-01-01"),
            "v/later": ListFacts(expires="9999-01-01"),
        }
    )
    found = {
        ("openrouter", "openai/gpt-6-luna"): "2026-09-22",
        ("openai", "gpt-6-luna"): "2026-09-22",
        ("anthropic", "claude-opus-5-5"): "2026-09-21",
        ("anthropic", "claude-3-5-haiku-latest"): "2024-11-04",
        ("anthropic", "claude-sonnet-4-0"): "2025-05-22",
        ("anthropic", "claude-sonnet-4-20250514"): "2025-05-22",
        ("openai", "gpt-unknown"): None,
        ("other", "x"): None,
    }
    assert {key: catalogue.released(*key) for key in found} == found
    ended = ("v/ends", "v/later", "v/gone", "openai/gpt-6-luna")
    assert [catalogue.retired("openrouter", m) for m in ended] == [
        True,
        False,
        True,
        False,
    ]
    # genai-prices keeps this model only to match old prices.
    assert catalogue.retired("anthropic", "claude-v1")
    assert not catalogue.retired("anthropic", "claude-opus-5-5")
    # An end at OpenRouter is not the end at OpenAI.
    assert not catalogue.retired("openai", "gpt-gone")


# ------------------------------------------------------------------ routes


async def _get(api: CatalogueApi, query: str = "") -> dict[str, Any]:
    response = await api.index(
        make_mocked_request("GET", f"/api/models/catalogue{query}")
    )
    data: dict[str, Any] = json.loads(response.text or "{}")
    return data


async def test_catalogue_route_filters(providers_env: StartEnv) -> None:
    env = await providers_env()
    api = CatalogueApi(env.component)
    data = await _get(api, "?provider=openai&q=gpt-6.2&reasoning=true")
    assert data["models"]
    assert {m["provider"] for m in data["models"]} == {"openai"}
    assert all("gpt-6.2" in m["model"] for m in data["models"])
    first = data["models"][0]
    assert set(first) >= {
        "provider",
        "model",
        "context_window",
        "prices",
        "reasoning",
        "first_seen",
        "allowed",
    }
    assert first["allowed"] is True
    limited = await _get(api, "?limit=3")
    assert len(limited["models"]) == 3
    assert limited["total"] > 3
    assert limited["refresh_enabled"] is False
    for bad in ("?provider=x", "?reasoning=yes", "?limit=0", "?limit=abc"):
        with pytest.raises(ApiError) as err:
            await _get(api, bad)
        assert err.value.code == "invalid_query"


async def test_refresh_route(providers_env: StartEnv) -> None:
    off = await providers_env()
    with pytest.raises(ApiError) as err:
        await CatalogueApi(off.component).refresh(
            make_mocked_request("POST", "/api/models/catalogue/refresh")
        )
    assert err.value.code == "refresh_disabled"

    env = await providers_env(refresh_openrouter_prices=True)
    api = CatalogueApi(env.component)
    env.fake.reply(route("openrouter", "/models"), Reply(status=503, json_body={}))
    with pytest.raises(ApiError) as err:
        await api.refresh(make_mocked_request("POST", "/api/models/catalogue/refresh"))
    assert err.value.code == "refresh_failed"
    _reply_lists(env, _model("newvendor/a"))
    response = await api.refresh(
        make_mocked_request("POST", "/api/models/catalogue/refresh")
    )
    assert json.loads(response.text or "{}")["sources"]["openrouter"]["refreshed_at"]
    assert env.component.catalogue.get("openrouter", "newvendor/a") is not None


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


async def test_the_listing_says_whether_the_price_is_known(
    providers_env: StartEnv,
) -> None:
    """TASK-156 review N3: ``price_known`` is false for a model that the
    meter cannot price."""
    env = await providers_env()
    providers = env.component
    providers.meter.prices.set_openrouter(
        {"newvendor/priced": PRICED, "newvendor/dynamic": {"prompt": "-1"}}, "v"
    )
    facts = ListFacts(context_length=1000, reasoning=False, first_seen=None)
    providers.catalogue.set_openrouter(
        {"newvendor/priced": facts, "newvendor/dynamic": facts}
    )
    data = await _get(CatalogueApi(providers), "?q=newvendor/")
    known = {m["model"]: m["price_known"] for m in data["models"]}
    assert known == {"newvendor/priced": True, "newvendor/dynamic": False}
    luna = await _get(CatalogueApi(providers), "?provider=openai&q=gpt-6-luna")
    assert luna["models"][0]["price_known"] is True


def test_a_new_snapshot_rebuilds_the_catalogue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TASK-156 review N7: the catalogue compares the snapshot object, not
    its id, so a new snapshot always rebuilds it."""
    from hagent_app.providers import catalogue as catalogue_module  # noqa: PLC0415

    real = get_snapshot()
    current = [real]
    monkeypatch.setattr(catalogue_module, "get_snapshot", lambda: current[0])
    catalogue = ModelCatalogue(PriceTable())
    catalogue.entries()
    built = catalogue._built
    catalogue.entries()
    assert catalogue._built is built
    current[0] = copy.copy(real)
    catalogue.entries()
    assert catalogue._built is not built


async def test_a_store_error_does_not_stop_the_refresh(
    providers_env: StartEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-156 review N4: each error of a refresh is a recorded failure,
    so the refresh loop goes on."""
    from hagent_app.providers import refresh as refresh_module  # noqa: PLC0415

    env = await providers_env()
    _reply_lists(env, _model("newvendor/a"))
    prices = env.component.meter.prices
    catalogue = ModelCatalogue(prices)

    async def locked(*_args: Any) -> None:
        msg = "database is locked"
        raise sqlite3.OperationalError(msg)

    monkeypatch.setattr(refresh_module, "store_lists", locked)
    async with env.fake.client() as client:
        refresher = ModelListRefresher(
            env.db, prices, catalogue, OPENROUTER_BASE, client
        )
        assert await refresher.refresh_safely() is False
    assert catalogue.error == "OperationalError: database is locked"
    assert catalogue.error_at is not None


# ------------------------------------------------- sort and key (TASK-226/229)


def _priced(prompt: str, completion: str) -> dict[str, str]:
    return {"prompt": prompt, "completion": completion}


async def _sort_env(providers_env: StartEnv) -> ProvidersEnv:
    """Four OpenRouter models in this catalogue order: ``a`` costs most,
    ``b`` and ``d`` cost the same, ``c`` has no price."""
    env = await providers_env()
    providers = env.component
    providers.meter.prices.set_openrouter(
        {
            "sortvendor/a": _priced("0.00001", "0.00003"),
            "sortvendor/b": _priced("0.000001", "0.000002"),
            "sortvendor/c": {"prompt": "-1"},
            "sortvendor/d": _priced("0.000002", "0.000001"),
        },
        "v",
    )
    facts = ListFacts(context_length=1000, reasoning=False, first_seen=None)
    providers.catalogue.set_openrouter(
        {f"sortvendor/{m}": facts for m in ("a", "b", "c", "d")}
    )
    return env


def _ids(data: dict[str, Any]) -> list[str]:
    return [m["model"].removeprefix("sortvendor/") for m in data["models"]]


async def test_catalogue_sort(
    providers_env: StartEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-226: no sort keeps the catalogue order. ``price`` sorts by input
    plus output rate, no price last. ``tier`` sorts light, standard, heavy,
    no tier last. Ties keep the catalogue order. The sort runs before the
    limit."""
    env = await _sort_env(providers_env)
    providers = env.component
    api = CatalogueApi(providers)
    plain = await _get(api, "?q=sortvendor/")
    order = _ids(plain)
    assert sorted(order) == ["a", "b", "c", "d"]
    assert order == _ids(await _get(api, "?q=sortvendor/&sort="))
    # b and d cost the same (3 USD per million): the catalogue order stays.
    ties = [m for m in order if m in {"b", "d"}]
    assert _ids(await _get(api, "?q=sortvendor/&sort=price")) == [*ties, "a", "c"]
    # The sort runs before the limit: the cheapest model comes first.
    cheapest = await _get(api, "?q=sortvendor/&sort=price&limit=1")
    assert _ids(cheapest) == ties[:1]
    assert cheapest["total"] == 4

    tiers = {"sortvendor/a": "light", "sortvendor/c": "heavy", "sortvendor/d": "light"}

    def label(provider: str, model: str) -> dict[str, str | None]:
        return {"tier": tiers.get(model), "note": None}

    monkeypatch.setattr(providers, "model_label", label)
    lights = [m for m in order if m in {"a", "d"}]
    assert _ids(await _get(api, "?q=sortvendor/&sort=tier")) == [*lights, "c", "b"]
    tiered = await _get(api, "?q=sortvendor/&sort=tier&limit=2")
    assert _ids(tiered) == lights
    for bad in ("?sort=name", "?sort=PRICE", "?sort=price,tier"):
        with pytest.raises(ApiError) as err:
            await _get(api, bad)
        assert err.value.code == "invalid_query"


async def test_catalogue_says_whether_the_provider_has_a_key(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-229: ``has_key`` is true when a key is set for the provider of
    the model. The key value never appears in the answer."""
    for name in (
        "HAGENT_OPENAI_API_KEY",
        "HAGENT_OPENROUTER_API_KEY",
        "HAGENT_ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    secret = "sk-or-unique-test-key-229"
    env = await ProvidersEnv.start(
        tmp_path / "env",
        None,
        {"openai_api_key": "", "openrouter_api_key": secret},
    )
    try:
        api = CatalogueApi(env.component)
        response = await api.index(make_mocked_request("GET", "/api/models/catalogue"))
        assert secret not in (response.text or "")
        data = json.loads(response.text or "{}")
        by_provider: dict[str, set[bool]] = {}
        for m in data["models"]:
            by_provider.setdefault(m["provider"], set()).add(m["has_key"])
        assert by_provider["openrouter"] == {True}
        assert by_provider["openai"] == {False}
        assert by_provider["anthropic"] == {False}
    finally:
        await env.close()


async def test_list_price_is_the_price_without_the_override(
    providers_env: StartEnv,
) -> None:
    env = await providers_env(
        price_overrides={"openai:gpt-6.2-sol": {"input": 3, "output": 9}}
    )
    api = CatalogueApi(env.component)

    async def get(query: str) -> dict[str, Any]:
        response = await api.list_price(
            make_mocked_request("GET", f"/api/models/list-price{query}")
        )
        data: dict[str, Any] = json.loads(response.text or "{}")
        return data

    found = await get("?model=openai:gpt-6.2-sol")
    listed = PriceTable().cost("openai", "gpt-6.2-sol", TokenUsage()).rates
    assert listed is not None
    assert listed.input != Decimal(3)
    assert found["model"] == "openai:gpt-6.2-sol"
    assert found["source"] == "genai-prices:openai"
    assert found["prices"]["input"] == float(listed.input)
    assert found["prices"]["output"] == float(listed.output)

    unknown = await get("?model=openai:no-such-model")
    assert (unknown["prices"], unknown["source"]) == (None, None)

    for query in ("", "?model=gpt-6.2-sol", "?model=openai:", "?model=:m"):
        with pytest.raises(ApiError) as err:
            await get(query)
        assert err.value.code == "invalid_query"
