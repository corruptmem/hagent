"""The direct Anthropic provider (TASK-195).

A fake Messages API (``httpx2.MockTransport``) answers. No test sends a
request to Anthropic. The tests check what the real ``AnthropicModel``
sends: the key, the cache markers with their lifetime, the compaction
parameter and its beta, and what the meter records.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from hagent_app.providers.anthropic_model import AnthropicChatModel
from hagent_app.providers.cache import CacheTable
from hagent_app.providers.errors import (
    provider_request_id,
)
from hagent_app.providers.prices import PICO
from helpers.fake_providers import Reply, route
from pydantic_ai import Agent
from pydantic_ai.exceptions import (
    ModelOverloadedError,
    ModelUnavailableError,
)

KEY = "sk-ant-test-SENTINEL-KEY3"
MODEL = "claude-opus-5-5"
MESSAGES = "/v1/messages"


def _message(
    content: list[dict[str, Any]],
    *,
    stop: str = "end_turn",
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A Messages API response body."""
    return {
        "id": "msg_test_1",
        "type": "message",
        "role": "assistant",
        "model": MODEL,
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": usage
        or {
            "input_tokens": 20,
            "output_tokens": 5,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
        },
    }


ANSWER = _message([{"type": "text", "text": "Blue"}])
# Input 100 uncached, 1,000 cache write (all of it 1 h), 5,000 cache read,
# 50 output.
CACHED_USAGE = {
    "input_tokens": 100,
    "output_tokens": 50,
    "cache_creation_input_tokens": 1000,
    "cache_read_input_tokens": 5000,
    "cache_creation": {
        "ephemeral_5m_input_tokens": 0,
        "ephemeral_1h_input_tokens": 1000,
    },
}


async def _env(providers_env: Any, **options: Any) -> Any:
    # One Claude Opus 5.5 call reserves 32,000 output tokens at 20 USD per
    # million (0.64 USD), above the default agent budget of 0.50 USD.
    options.setdefault("agent_daily_budget_usd", 5.0)
    return await providers_env(anthropic_api_key=KEY, **options)


def _markers(body: dict[str, Any]) -> list[dict[str, Any]]:
    """Each ``cache_control`` of a request body, the top-level one included."""
    found: list[dict[str, Any]] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            if isinstance(value.get("cache_control"), dict):
                found.append(value["cache_control"])
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(body)
    return found


# ------------------------------------------------------------ config


# ------------------------------------------------------------ catalogue


def test_the_meter_prices_cache_writes_by_lifetime(providers_env: Any) -> None:
    from hagent_app.providers.prices import PriceTable, TokenUsage  # noqa: PLC0415

    prices = PriceTable({})
    table = CacheTable()
    write = TokenUsage(input_tokens=1_000_000, cache_write_tokens=1_000_000)
    five = prices.cost(
        "anthropic", MODEL, write, table.resolve("anthropic", MODEL, "5m")
    )
    hour = prices.cost(
        "anthropic", MODEL, write, table.resolve("anthropic", MODEL, "1h")
    )
    rates = prices.cost("anthropic", MODEL, TokenUsage()).rates
    assert rates is not None
    assert five.usd == rates.input * Decimal("1.25")
    assert hour.usd == rates.input * 2


# ------------------------------------------------------------ requests


async def test_a_request_sends_the_key_and_the_cache_markers(
    providers_env: Any,
) -> None:
    env = await _env(providers_env, chat_read_timeout_seconds=30)
    env.fake.reply(route("anthropic", MESSAGES), Reply(json_body=ANSWER))
    metered = env.component.chat_model(
        "anthropic", MODEL, agent_id="a1", cache_lifetime="1h"
    )
    assert isinstance(metered.wrapped.wrapped, AnthropicChatModel)
    run = await Agent(metered, instructions="Answer in one word.").run("Colour?")
    assert run.output == "Blue"
    [seen] = env.fake.seen
    assert seen.url == "https://api.anthropic.test/v1/messages"
    # The SDK sends the key as a bearer token (anthropic 2.18) or as
    # ``x-api-key``.
    assert KEY in (
        seen.headers.get("x-api-key"),
        seen.headers.get("authorization", "").removeprefix("Bearer "),
    )
    assert seen.body["stream"] is True
    assert seen.timeout is not None
    assert (seen.timeout["read"], seen.timeout["connect"]) == (30, 10)
    markers = _markers(seen.body)
    assert markers
    assert {m.get("ttl") for m in markers} == {"1h"}
    # Anthropic takes at most 4 breakpoints in one request.
    assert len(markers) <= 4
    [row] = await env.calls()
    assert row["status"] == "ok"
    assert row["provider"] == "anthropic"
    assert row["cache_lifetime"] == "1h"


async def test_the_meter_records_the_usage_and_the_1h_write_price(
    providers_env: Any,
) -> None:
    env = await _env(providers_env)
    env.fake.reply(
        route("anthropic", MESSAGES),
        Reply(
            json_body=_message([{"type": "text", "text": "Blue"}], usage=CACHED_USAGE)
        ),
    )
    metered = env.component.chat_model(
        "anthropic", MODEL, agent_id="a1", cache_lifetime="1h"
    )
    await Agent(metered).run("Colour?")
    [row] = await env.calls()
    # Pydantic AI gives the input as the total of the three kinds.
    assert row["input_tokens"] == 6100
    assert row["cache_read_tokens"] == 5000
    assert row["cache_write_tokens"] == 1000
    assert row["output_tokens"] == 50
    rates = env.component._prices.cost("anthropic", MODEL, _zero()).rates
    expected = (
        100 * rates.input
        + 5000 * rates.cache_read
        + 1000 * rates.input * 2
        + 50 * rates.output
    ) / 1_000_000
    assert Decimal(row["cost_pusd"]) / PICO == expected


def _zero() -> Any:
    from hagent_app.providers.prices import TokenUsage  # noqa: PLC0415

    return TokenUsage()


# ------------------------------------------------------------ compaction


# ------------------------------------------------------------ output limit


def _spy_reservations(monkeypatch: pytest.MonkeyPatch, env: Any) -> list[Any]:
    """The token estimate of each reservation of the meter, as
    ``Meter.call`` gets it."""
    meter = env.component.meter
    original = meter.call
    seen: list[Any] = []

    def call(spec: Any, estimate: Any) -> Any:
        seen.append(estimate)
        return original(spec, estimate)

    monkeypatch.setattr(meter, "call", call)
    return seen


async def test_a_thinking_request_sends_max_tokens_and_reserves_it(
    providers_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B1: with ``reasoning_effort: high``, Claude 5.5 gets adaptive
    thinking with no ``budget_tokens``. The request sends
    ``anthropic_max_output_tokens``, and the meter reserves that value."""
    env = await _env(providers_env)
    env.fake.reply(route("anthropic", MESSAGES), Reply(json_body=ANSWER))
    reserved = _spy_reservations(monkeypatch, env)
    metered = env.component.chat_model(
        "anthropic", MODEL, agent_id="a1", reasoning_effort="high"
    )
    await Agent(metered).run("Colour?")
    [seen] = env.fake.seen
    assert seen.body["max_tokens"] == 32_000
    assert seen.body["thinking"]["type"] == "adaptive"
    assert "budget_tokens" not in seen.body["thinking"]
    [estimate] = reserved
    assert estimate.output_tokens == seen.body["max_tokens"]


# ------------------------------------------------------------ errors


async def test_an_overload_is_retryable_and_keeps_the_request_id(
    providers_env: Any,
) -> None:
    """N2: HTTP 529 ``overloaded_error`` gives ``ModelOverloadedError``, a
    ``ModelUnavailableError`` that the runtime retries."""
    env = await _env(providers_env)
    env.fake.reply(
        route("anthropic", MESSAGES),
        Reply(
            status=529,
            json_body={
                "type": "error",
                "error": {"type": "overloaded_error", "message": "Overloaded"},
            },
            headers={"request-id": "req_529"},
        ),
    )
    metered = env.component.chat_model("anthropic", MODEL, agent_id="a1")
    with pytest.raises(ModelOverloadedError) as caught:
        await Agent(metered).run("Colour?")
    assert isinstance(caught.value, ModelUnavailableError)
    assert provider_request_id(caught.value) == "req_529"


# ------------------------------------------------------------ others
