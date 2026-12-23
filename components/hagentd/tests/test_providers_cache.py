"""Prompt cache lifetimes (task-29): the table, the request forms and prices.

The request tests send each request to the fake provider API and read the
JSON body. No test calls a provider API.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

import pytest
from hagent_app.providers.cache import (
    CacheTable,
    CacheUse,
    entry_from_data,
    price_effect,
    rule_entry,
)
from hagent_app.providers.catalogue import ModelCatalogue
from hagent_app.providers.chat import CHARS_PER_TOKEN
from hagent_app.providers.meter import CallSpec
from hagent_app.providers.prices import PriceTable, TokenUsage, to_pusd
from helpers.fake_providers import Reply, fixture, route
from helpers.providers_env import ProvidersEnv
from pydantic_ai import Agent, CachePoint
from pydantic_ai.capabilities import Caching

StartEnv = Callable[..., Awaitable[ProvidersEnv]]

# ------------------------------------------------------------------ table


def test_built_in_table_covers_each_form() -> None:
    table = CacheTable()
    assert table.supported("openai", "gpt-6-luna") == ("30m", "12h")
    assert table.supported("openai", "gpt-5-mini") == ("in_memory", "24h")
    assert table.supported("openai", "gpt-5.5") == ("24h",)
    assert table.supported("openrouter", "openai/gpt-5.6-sol") == ("30m", "12h")
    assert table.supported("openrouter", "anthropic/claude-sonnet-4.6") == (
        "5m",
        "1h",
    )
    # No source confirms prompt_cache_retention through OpenRouter.
    assert table.supported("openrouter", "openai/gpt-5.5") == ()
    assert table.supported("openai", "unknown-model") == ()
    # Each rule entry is valid in its JSON form.
    for key in (
        "openai:gpt-6-luna",
        "openai:gpt-5-mini",
        "openai:gpt-5.5",
        "openrouter:anthropic/claude-sonnet-4.6",
    ):
        provider, _, model = key.partition(":")
        entry = rule_entry(provider, model)
        assert entry is not None
        assert (
            entry_from_data(
                key,
                {
                    "form": entry.form,
                    "lifetimes": {k: str(v) for k, v in entry.lifetimes.items()},
                    "default": entry.default,
                    "default_needs_markers": entry.default_needs_markers,
                },
            )
            == entry
        )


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


def test_a_rule_applies_only_to_a_catalogue_model() -> None:
    """TASK-156 AC #2 (review S3): family rules plus catalogue membership.
    The genai-prices snapshot is in the catalogue, so the built-in models
    keep their entries with no OpenRouter list."""
    table = CacheTable(catalogue=ModelCatalogue(PriceTable()))
    assert table.supported("openai", "gpt-6.2-sol") == ("30m", "12h")
    assert table.supported("openai", "gpt-6-luna") == ("30m", "12h")
    # A dated snapshot of a catalogue model, and an OpenRouter variant.
    assert table.supported("openai", "gpt-6.2-sol-2027-01-01") == ("30m", "12h")
    assert table.supported("openrouter", "openai/gpt-6-sol:free") == ("30m", "12h")
    assert table.supported("openrouter", "anthropic/claude-opus-5.5") == (
        "5m",
        "1h",
    )
    # A typing error matches the rule, but is not in the catalogue.
    assert table.supported("openai", "gpt-6.2-sool") == ()
    assert table.supported("openai", "gpt-6-lunaa") == ()
    assert table.supported("openrouter", "anthropic/claude-opus-5.5-typo") == ()
    # An override applies with no catalogue entry.
    table.set_overrides(
        {"openai:gpt-6.2-sool": {"form": "openai_ttl", "lifetimes": {"30m": 1.25}}}
    )
    assert table.supported("openai", "gpt-6.2-sool") == ("30m",)


def test_overrides_add_replace_and_remove() -> None:
    table = CacheTable(
        {
            "openai:custom-model": {
                "form": "openai_ttl",
                "lifetimes": {"30m": 1.25, "12h": 3},
                "default": "30m",
            },
            "openai:gpt-6-luna": {"form": "openai_ttl", "lifetimes": {"30m": 1.25}},
            "openrouter:anthropic/claude-sonnet-4.6": {
                "form": "anthropic_cache_control",
                "lifetimes": {},
            },
        }
    )
    assert table.supported("openai", "custom-model") == ("30m", "12h")
    assert table.supported("openai", "gpt-6-luna") == ("30m",)
    assert table.supported("openrouter", "anthropic/claude-sonnet-4.6") == ()
    # set_overrides replaces the whole override layer.
    table.set_overrides({})
    assert table.supported("openai", "gpt-6-luna") == ("30m", "12h")
    assert table.supported("openai", "custom-model") == ()


@pytest.mark.parametrize(
    ("key", "raw", "message"),
    [
        ("gpt-6", {"form": "openai_ttl"}, "<provider>:<model>"),
        ("openai:m", {"form": "other"}, "form must be one of"),
        ("openrouter:m", {"form": "openai_retention"}, "does not take form"),
        ("openai:m", {"form": "anthropic_cache_control"}, "does not take form"),
        ("openai:m", {"form": "openai_ttl", "lifetimes": {"24h": 1}}, "takes the"),
        ("openai:m", {"form": "openai_ttl", "default": "1h"}, "the default"),
    ],
)
def test_invalid_entries_are_refused(
    key: str, raw: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        entry_from_data(key, raw)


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


def test_price_effect_text() -> None:
    assert price_effect("12h", Decimal("2.5")) == (
        "12 hours: cache writes cost 2.5x input"
    )
    assert price_effect("1h", Decimal(2)) == "1 hour: cache writes cost 2x input"
    assert price_effect("24h", Decimal(1)) == "24 hours: no cache-write charge"
    data = CacheTable(catalogue=ModelCatalogue(PriceTable())).to_data()
    luna = data["models"]["openai:gpt-6-luna"]
    assert luna["default"] == "30m"
    assert [x["effect"] for x in luna["lifetimes"]] == [
        "30 minutes: cache writes cost 1.25x input",
        "12 hours: cache writes cost 2.5x input",
    ]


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


async def test_openai_gpt_5_6_sends_prompt_cache_options(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    body = await _send(env, "openai", "gpt-6-luna", "12h")
    assert body["prompt_cache_options"] == {"mode": "implicit", "ttl": "12h"}
    assert "prompt_cache_retention" not in body


async def test_openai_before_5_6_sends_prompt_cache_retention(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    body = await _send(env, "openai", "gpt-5-mini", "in_memory")
    assert body["prompt_cache_retention"] == "in_memory"
    assert "prompt_cache_options" not in body
    body = await _send(env, "openai", "gpt-5.5", "24h")
    assert body["prompt_cache_retention"] == "24h"


async def test_openrouter_openai_sends_prompt_cache_options(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    body = await _send(env, "openrouter", "openai/gpt-5.6-sol", "30m")
    assert body["prompt_cache_options"] == {"mode": "implicit", "ttl": "30m"}
    assert "prompt_cache_retention" not in body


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


@pytest.mark.parametrize(
    ("provider", "model", "lifetime"),
    [
        ("openai", "gpt-6-luna", None),
        ("openai", "gpt-5-mini", None),
        ("openrouter", "anthropic/claude-sonnet-4.6", None),
        # Not in the table, or not supported: nothing is sent.
        ("openrouter", "openai/gpt-5.5", "24h"),
        # A known model with no cache rule (TASK-157: an unknown model now
        # fails before the request).
        ("openai", "gpt-4.1", "12h"),
        ("openai", "gpt-6-luna", "24h"),
    ],
)
async def test_nothing_is_sent_without_a_supported_lifetime(
    providers_env: StartEnv, provider: str, model: str, lifetime: str | None
) -> None:
    env = await providers_env(unknown_price_reserve_usd=0.01)
    body = await _send(env, provider, model, lifetime)
    assert _cache_fields(body) == {}
    assert _ttls(body) == []


async def test_settings_default_applies_where_supported(
    providers_env: StartEnv,
) -> None:
    env = await providers_env(default_cache_lifetime="12h")
    body = await _send(env, "openai", "gpt-6-luna", None)
    assert body["prompt_cache_options"] == {"mode": "implicit", "ttl": "12h"}
    # The definition value wins over the default.
    body = await _send(env, "openai", "gpt-6-luna", "30m")
    assert body["prompt_cache_options"] == {"mode": "implicit", "ttl": "30m"}
    # A model without 12h gets nothing.
    body = await _send(env, "openai", "gpt-5-mini", None)
    assert _cache_fields(body) == {}


async def test_overrides_reach_the_request(providers_env: StartEnv) -> None:
    env = await providers_env(
        unknown_price_reserve_usd=0.01,
        cache_lifetime_overrides={
            "openai:gpt-6.9-test": {
                "form": "openai_ttl",
                "lifetimes": {"12h": 2.5},
            }
        },
    )
    body = await _send(env, "openai", "gpt-6.9-test", "12h")
    assert body["prompt_cache_options"] == {"mode": "implicit", "ttl": "12h"}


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


def test_override_rate_for_a_lifetime_wins() -> None:
    table = PriceTable(
        {"openai:m": {**OVERRIDE, "cache_write_lifetimes": {"12h": 6, "30m": 3}}}
    )
    sent = table.cost("openai", "m", _usage(), CacheUse("12h", True, Decimal("2.5")))
    assert sent.rates is not None
    assert sent.rates.cache_write_rate == 6
    # The override rate also applies to the provider default lifetime.
    default = table.cost("openai", "m", _usage(), CacheUse("30m", False))
    assert default.rates is not None
    assert default.rates.cache_write_rate == 3


def test_genai_prices_total_gets_the_lifetime_write_rate() -> None:
    table = PriceTable()
    usage = _usage()
    base = table.cost("openai", "gpt-6-luna", usage)
    long = table.cost(
        "openai", "gpt-6-luna", usage, CacheUse("12h", True, Decimal("2.5"))
    )
    assert base.rates is not None
    assert long.rates is not None
    assert long.rates.cache_write_rate == base.rates.input * Decimal("2.5")
    delta = (
        4000 * (long.rates.cache_write_rate - base.rates.cache_write_rate) / 1_000_000
    )
    assert long.usd == base.usd + delta
    assert long.usd > base.usd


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


async def test_reservation_without_cache_uses_the_input_rate(
    providers_env: StartEnv,
) -> None:
    # gpt-5-mini has no default lifetime: no cache, no cache-write price.
    env = await providers_env(
        price_overrides={"openai:gpt-5-mini": OVERRIDE},
        agent_daily_budget_usd=100.0,
        installation_daily_budget_usd=100.0,
    )
    env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    model = env.component.chat_model("openai", "gpt-5-mini", agent_id="a1")
    window = model.context_window
    assert window is not None
    await Agent(model).run("x" * (window * CHARS_PER_TOKEN * 2))
    [row] = await env.calls()
    assert row["reserved_pusd"] == to_pusd(Decimal(window * 2 + 4096 * 8) / 10**6)


async def test_meter_records_the_provider_default(providers_env: StartEnv) -> None:
    env = await providers_env()
    env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    model = env.component.chat_model("openai", "gpt-6-luna", agent_id="a1")
    await Agent(model, instructions="Answer.").run("Hi")
    env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    model = env.component.chat_model("openai", "gpt-5-mini", agent_id="a1")
    await Agent(model, instructions="Answer.").run("Hi")
    first, second = await env.calls()
    assert (first["cache_lifetime"], first["cache_lifetime_sent"]) == ("30m", 0)
    assert (second["cache_lifetime"], second["cache_lifetime_sent"]) == (None, 0)


async def test_provider_cost_counts_and_drift_includes_writes(
    providers_env: StartEnv,
) -> None:
    rates = {"input": 3.0, "output": 15.0, "cache_read": 0.3, "cache_write": 3.75}
    env = await providers_env(
        price_overrides={"openrouter:anthropic/claude-sonnet-4.6": rates}
    )
    body = _openrouter_body()
    body["usage"]["prompt_tokens"] = 7000
    body["usage"]["completion_tokens"] = 100
    details = body["usage"]["prompt_tokens_details"]
    details["cached_tokens"] = 2000
    details["cache_write_tokens"] = 4000
    # 1h writes cost 2x input: 1000 x 3 + 2000 x 0.3 + 4000 x 6 + 100 x 15.
    computed = Decimal(1000 * 3 + 2000 * 0.3 + 4000 * 6 + 100 * 15) / 10**6
    body["usage"]["cost"] = float(computed * Decimal("1.1"))
    env.fake.reply(route("openrouter", "/chat/completions"), Reply(json_body=body))
    model = env.component.chat_model(
        "openrouter", "anthropic/claude-sonnet-4.6", agent_id="a1", cache_lifetime="1h"
    )
    await Agent(model, instructions="Answer.").run("Hi")
    [row] = await env.calls()
    assert row["cache_lifetime"] == "1h"
    assert row["cost_source"] == "provider"
    assert row["computed_cost_pusd"] == to_pusd(computed)
    assert row["cost_pusd"] == row["provider_cost_pusd"]
    assert row["drift"] == pytest.approx(0.1)


def test_call_spec_carries_the_lifetime() -> None:
    use = CacheUse("12h", True, Decimal("2.5"))
    spec = CallSpec("a1", "openai", "chat", "gpt-6-luna", "openai", cache=use)
    assert spec.cache == use


# ------------------------------------------------- with the Caching capability


def _breakpoints(body: dict[str, Any]) -> int:
    text = json.dumps(body)
    return text.count("prompt_cache_breakpoint") + text.count("cache_control")


def _two_tools() -> list[Any]:
    def first(x: int) -> int:
        """A tool."""
        return x

    def second(x: int) -> int:
        """Another tool."""
        return x

    return [first, second]


async def _send_turn_like(
    env: ProvidersEnv, provider: str, model: str, lifetime: str | None
) -> dict[str, Any]:
    """A request as an agent turn sends it: the Caching capability, tools and
    a cache point after the history (``turns/runner.py``)."""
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
    agent = Agent(
        metered,
        instructions="Answer in one word.",
        tools=_two_tools(),
        capabilities=[Caching()],
    )
    await agent.run(["history entry", CachePoint(), "now"])
    body = env.fake.seen[-1].body
    assert isinstance(body, dict)
    return body


@pytest.mark.parametrize(
    ("provider", "model", "lifetime", "default"),
    [
        ("openai", "gpt-6-luna", "12h", "30m"),
        ("openrouter", "openai/gpt-5.6-sol", "30m", None),
        ("openrouter", "anthropic/claude-sonnet-4.6", "1h", "5m"),
        ("openai", "gpt-5-mini", "24h", None),
    ],
)
async def test_lifetime_keeps_the_breakpoints_of_the_caching_capability(
    providers_env: StartEnv,
    provider: str,
    model: str,
    lifetime: str,
    default: str | None,
) -> None:
    """A provider-specific cache setting turns off the unified ``cache``
    setting of the Caching capability. The lifetime must change only the
    lifetime, not the breakpoints."""
    env = await providers_env()
    base = await _send_turn_like(env, provider, model, None)
    sent = await _send_turn_like(env, provider, model, lifetime)
    assert _breakpoints(sent) == _breakpoints(base)
    if provider == "openai" and model == "gpt-5-mini":
        assert sent["prompt_cache_retention"] == lifetime
        assert "prompt_cache_retention" not in base
    elif "anthropic" in model:
        # Without a lifetime, the capability sends its own default (5m).
        assert set(_ttls(base)) == {default}
        assert set(_ttls(sent)) == {lifetime}
    else:
        assert sent["prompt_cache_options"] == {"mode": "implicit", "ttl": lifetime}
        if default is not None:
            assert base["prompt_cache_options"]["ttl"] == default


async def test_default_lifetime_is_recorded_when_the_request_has_markers(
    providers_env: StartEnv,
) -> None:
    """Without a lifetime, an Anthropic call caches at 5m only at cache
    markers. The meter records 5m (not sent) for a turn-like request, and
    nothing for a request without markers (an epoch summary)."""
    env = await providers_env()
    model = "anthropic/claude-sonnet-4.6"
    turn = await _send_turn_like(env, "openrouter", model, None)
    assert set(_ttls(turn)) == {"5m"}
    await _send(env, "openrouter", model, None)  # no markers
    # A cache point alone also places a marker.
    env.fake.reply(
        route("openrouter", "/chat/completions"), Reply(json_body=_openrouter_body())
    )
    metered = env.component.chat_model("openrouter", model, agent_id="a1")
    await Agent(metered, instructions="Answer.").run(["history", CachePoint(), "now"])
    rows = await env.calls()
    assert [(r["cache_lifetime"], r["cache_lifetime_sent"]) for r in rows] == [
        ("5m", 0),
        (None, 0),
        ("5m", 0),
    ]
    # A sent lifetime is recorded as sent, with or without markers.
    await _send_turn_like(env, "openrouter", model, "1h")
    last = (await env.calls())[-1]
    assert (last["cache_lifetime"], last["cache_lifetime_sent"]) == ("1h", 1)
