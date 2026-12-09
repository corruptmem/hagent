"""The direct Anthropic provider (TASK-195).

A fake Messages API (``httpx2.MockTransport``) answers. No test sends a
request to Anthropic. The tests check what the real ``AnthropicModel``
sends: the key, the cache markers with their lifetime, the compaction
parameter and its beta, and what the meter records.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest
from hagent_app.code.capabilities import supports_native_compaction
from hagent_app.knowledge.embedder import parse_provider
from hagent_app.providers.anthropic_model import AnthropicChatModel
from hagent_app.providers.breakpoints import collapse_unverified
from hagent_app.providers.cache import CacheTable
from hagent_app.providers.chat import build_chat_model
from hagent_app.providers.config import (
    KEY_ENV,
    ConfigKeySource,
    ProvidersConfig,
    configured_keys,
)
from hagent_app.providers.errors import (
    MissingKeyError,
    provider_request_id,
    request_id_of,
)
from hagent_app.providers.prices import PICO
from helpers.fake_providers import Reply, route
from pydantic_ai import Agent
from pydantic_ai.exceptions import (
    ModelOverloadedError,
    ModelQuotaExceededError,
    ModelUnavailableError,
)
from pydantic_ai.messages import (
    CompactionPart,
    ModelRequest,
    ModelResponse,
    TextPart,
)
from pydantic_ai.models import ModelRequestContext, ModelRequestParameters

KEY = "sk-ant-test-SENTINEL-0003"
MODEL = "claude-opus-5-5"
MESSAGES = "/v1/messages"
COMPACTION_BETA = "compact-2026-09-04"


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
SUMMARY = "The user asked for a primary colour. The answer was blue."
COMPACTED = _message(
    [{"type": "compaction", "content": SUMMARY, "signature": "sig-1"}],
    stop="compaction",
    usage={
        "input_tokens": 10,
        "output_tokens": 40,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 900,
    },
)


async def _env(providers_env: Any, **options: Any) -> Any:
    # One Claude Opus 5.5 call reserves 32,000 output tokens at 20 USD per
    # million (0.64 USD), above the default agent budget of 0.50 USD.
    options.setdefault("agent_daily_budget_usd", 5.0)
    return await providers_env(anthropic_api_key=KEY, **options)


def _context(model: Any) -> ModelRequestContext:
    return ModelRequestContext(
        model=model,
        messages=[
            ModelRequest.user_text_prompt("Name a primary colour."),
            ModelResponse(parts=[TextPart("Blue")]),
            ModelRequest.user_text_prompt("Thanks."),
        ],
        model_settings=None,
        model_request_parameters=ModelRequestParameters(),
    )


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


def test_the_key_comes_from_the_options_and_the_environment() -> None:
    config = ProvidersConfig(anthropic_api_key="from-options-1234")
    assert ("anthropic", "from-options-1234") in configured_keys(config)
    assert KEY_ENV["anthropic"] == "HAGENT_ANTHROPIC_API_KEY"
    keys = ConfigKeySource(config, env={"HAGENT_ANTHROPIC_API_KEY": "from-env-5678"})
    secret = keys.key("anthropic")
    assert secret is not None
    assert secret.reveal() == "from-env-5678"
    # The base URL has no /v1: the SDK adds /v1/messages.
    assert config.base_url("anthropic") == "https://api.anthropic.com"


def test_without_a_key_no_model_is_built() -> None:
    config = ProvidersConfig()
    with pytest.raises(MissingKeyError):
        build_chat_model("anthropic", MODEL, ConfigKeySource(config, env={}), config)


def test_the_anthropic_request_id_header_is_read() -> None:
    assert request_id_of({"request-id": "req_011"}) == "req_011"
    assert request_id_of({"x-request-id": "a", "request-id": "b"}) == "a"


def test_anthropic_has_no_embeddings() -> None:
    assert parse_provider("openai") == "openai"
    with pytest.raises(ValueError, match="anthropic"):
        parse_provider("anthropic")


# ------------------------------------------------------------ catalogue


async def test_the_catalogue_lists_the_claude_models(providers_env: Any) -> None:
    env = await _env(providers_env)
    entry = env.component.catalogue.get("anthropic", MODEL)
    assert entry is not None
    assert entry.context_window == 1_000_000
    assert entry.reasoning is True
    assert entry.rates is not None
    assert env.component.model_known("anthropic", MODEL)
    assert not env.component.model_known("anthropic", "claude-opus-5-5-typo")


def test_the_cache_table_gives_direct_claude_models_the_anthropic_form() -> None:
    table = CacheTable()
    entry = table.entry("anthropic", MODEL)
    assert entry is not None
    assert entry.form == "anthropic_cache_control"
    assert dict(entry.lifetimes) == {"5m": Decimal("1.25"), "1h": Decimal(2)}
    assert entry.default_needs_markers
    use = table.resolve("anthropic", MODEL, "1h")
    assert table.settings_for("anthropic", MODEL, use) == {
        "anthropic_cache_tool_definitions": "1h",
        "anthropic_cache_instructions": "1h",
        "anthropic_cache": "1h",
    }
    # An OpenRouter Claude model keeps the OpenRouter settings.
    routed = "anthropic/claude-opus-5.5"
    assert set(
        table.settings_for(
            "openrouter", routed, table.resolve("openrouter", routed, "1h")
        )
    ) == {
        "openrouter_cache_tool_definitions",
        "openrouter_cache_instructions",
        "openrouter_cache_messages",
    }
    # Claude 2 and a model of another family get no entry.
    assert table.entry("anthropic", "claude-2") is None
    assert table.entry("anthropic", "gpt-6") is None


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


async def test_claude_on_anthropic_compacts_and_on_openrouter_resets(
    providers_env: Any,
) -> None:
    env = await _env(providers_env)
    direct = env.component.chat_model("anthropic", MODEL, agent_id=None)
    assert supports_native_compaction(direct)
    routed = env.component.chat_model(
        "openrouter", "anthropic/claude-opus-5.5", agent_id=None
    )
    assert not supports_native_compaction(routed)
    old = env.component.chat_model("anthropic", "claude-3-haiku", agent_id=None)
    assert not supports_native_compaction(old)


async def test_a_compaction_goes_through_the_meter_with_its_beta(
    providers_env: Any,
) -> None:
    env = await _env(
        providers_env, chat_read_timeout_seconds=30, chat_request_timeout_seconds=600
    )
    env.fake.reply(
        route("anthropic", MESSAGES),
        Reply(json_body=COMPACTED),
        Reply(json_body=ANSWER),
    )
    metered = env.component.chat_model(
        "anthropic", MODEL, agent_id="a1", cache_lifetime="5m"
    )
    response = await metered.compact_messages(_context(metered))
    [part] = response.parts
    assert isinstance(part, CompactionPart)
    assert part.content == SUMMARY
    # A normal request of the same model keeps the chat read timeout.
    await Agent(metered).run("Colour?")
    compact, chat = env.fake.seen
    assert compact.body["compaction"] == {"type": "summarize"}
    assert COMPACTION_BETA in compact.headers.get("anthropic-beta", "")
    assert compact.timeout is not None
    assert compact.timeout["read"] == 600
    assert chat.timeout is not None
    assert chat.timeout["read"] == 30
    assert "compaction" not in chat.body
    first, second = await env.calls()
    assert first["status"] == "ok"
    assert first["cache_read_tokens"] == 900
    assert first["output_tokens"] == 40
    assert second["status"] == "ok"


async def test_a_later_request_sends_the_summary_in_place_of_the_history(
    providers_env: Any,
) -> None:
    env = await _env(providers_env)
    env.fake.reply(route("anthropic", MESSAGES), Reply(json_body=COMPACTED))
    metered = env.component.chat_model("anthropic", MODEL, agent_id="a1")
    context = _context(metered)
    response = await metered.compact_messages(context)
    env.fake.reply(route("anthropic", MESSAGES), Reply(json_body=ANSWER))
    history = [*context.messages, response]
    await Agent(metered).run("And another?", message_history=history)
    sent = env.fake.seen[-1].body
    text = json.dumps(sent["messages"])
    assert SUMMARY in text
    assert "Name a primary colour." not in text
    assert COMPACTION_BETA in env.fake.seen[-1].headers.get("anthropic-beta", "")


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


async def test_the_output_limit_is_cut_to_the_model_maximum(
    providers_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A limit above the maximum output of the model: Pydantic AI sends the
    maximum, so the meter reserves the maximum."""
    env = await _env(providers_env, anthropic_max_output_tokens=500_000)
    env.fake.reply(route("anthropic", MESSAGES), Reply(json_body=ANSWER))
    reserved = _spy_reservations(monkeypatch, env)
    metered = env.component.chat_model("anthropic", MODEL, agent_id="a1")
    await Agent(metered).run("Colour?")
    [seen] = env.fake.seen
    assert seen.body["max_tokens"] == 128_000
    assert [e.output_tokens for e in reserved] == [128_000]


async def test_a_compaction_sends_its_own_max_tokens_and_reserves_it(
    providers_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B1: a compaction request sends ``compaction_max_output_tokens`` in
    place of the chat limit, and the meter reserves that value."""
    env = await _env(providers_env, compaction_max_output_tokens=12_000)
    env.fake.reply(
        route("anthropic", MESSAGES),
        Reply(json_body=COMPACTED),
        Reply(json_body=ANSWER),
    )
    reserved = _spy_reservations(monkeypatch, env)
    metered = env.component.chat_model(
        "anthropic", MODEL, agent_id="a1", reasoning_effort="high"
    )
    await metered.compact_messages(_context(metered))
    await Agent(metered).run("Colour?")
    compact, chat = env.fake.seen
    assert compact.body["compaction"] == {"type": "summarize"}
    assert compact.body["max_tokens"] == 12_000
    assert chat.body["max_tokens"] == 32_000
    assert [e.output_tokens for e in reserved] == [12_000, 32_000]


@pytest.mark.parametrize(
    ("model", "effort"),
    [
        # No known maximum output: Pydantic AI's own default (4,096), not
        # 32,000, which the API refuses for these models.
        ("claude-3-haiku", None),
        ("claude-opus-4-1", None),
        # Extended thinking with ``budget_tokens`` (no adaptive thinking):
        # ``max_tokens`` stays above the budget.
        ("claude-sonnet-4-5", "high"),
        ("claude-sonnet-4-5", "xhigh"),
        ("claude-3-7-sonnet-latest", "xhigh"),
    ],
)
async def test_older_models_get_a_max_tokens_that_the_api_takes(
    providers_env: Any,
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    effort: str | None,
) -> None:
    env = await _env(providers_env, agent_daily_budget_usd=50.0)
    env.fake.reply(route("anthropic", MESSAGES), Reply(json_body=ANSWER))
    reserved = _spy_reservations(monkeypatch, env)
    metered = env.component.chat_model(
        "anthropic", model, agent_id="a1", reasoning_effort=effort
    )
    await Agent(metered).run("Colour?")
    [seen] = env.fake.seen
    max_tokens = seen.body["max_tokens"]
    assert [e.output_tokens for e in reserved] == [max_tokens]
    if effort is None:
        assert max_tokens == 4096
    else:
        thinking = seen.body["thinking"]
        assert thinking["type"] == "enabled"
        assert thinking["budget_tokens"] < max_tokens


async def test_other_providers_send_no_max_tokens(providers_env: Any) -> None:
    """The limit is for the direct Anthropic provider only."""
    env = await _env(providers_env, openrouter_api_key="sk-or-test-0004")
    routed = env.component.chat_model(
        "openrouter", "anthropic/claude-opus-5.5", agent_id=None
    )
    assert "max_tokens" not in (routed.settings or {})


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


async def test_a_low_credit_balance_is_a_quota_error(providers_env: Any) -> None:
    """N2: "credit balance is too low" gives ``ModelQuotaExceededError``,
    which the runtime does not retry."""
    env = await _env(providers_env)
    env.fake.reply(
        route("anthropic", MESSAGES),
        Reply(
            status=400,
            json_body={
                "type": "error",
                "error": {
                    "type": "invalid_request_error",
                    "message": "Your credit balance is too low to access the API.",
                },
            },
        ),
    )
    metered = env.component.chat_model("anthropic", MODEL, agent_id="a1")
    with pytest.raises(ModelQuotaExceededError):
        await Agent(metered).run("Colour?")


async def test_an_error_in_the_first_stream_event_keeps_the_request_id(
    providers_env: Any,
) -> None:
    """N1: Pydantic AI reads the first event before the stream starts. An
    error event there keeps the ``request-id`` of the response."""
    env = await _env(providers_env)
    error = {
        "type": "error",
        "error": {"type": "overloaded_error", "message": "Overloaded"},
    }
    env.fake.reply(
        route("anthropic", MESSAGES),
        Reply(
            text=f"event: error\ndata: {json.dumps(error)}\n\n",
            headers={"content-type": "text/event-stream", "request-id": "req_sse"},
        ),
    )
    metered = env.component.chat_model("anthropic", MODEL, agent_id="a1")
    with pytest.raises(Exception) as caught:
        await Agent(metered).run("Colour?")
    assert provider_request_id(caught.value) == "req_sse"


# ------------------------------------------------------------ others


async def test_the_collapse_is_not_verified_on_the_direct_provider(
    providers_env: Any,
) -> None:
    env = await _env(providers_env)
    metered = env.component.chat_model("anthropic", MODEL, agent_id=None)
    reason = collapse_unverified(metered)
    assert reason is not None
    assert "direct Anthropic" in reason


async def test_an_anthropic_key_gives_no_credit_read_and_no_warning(
    providers_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-186 reads only the OpenRouter balance. Anthropic has no balance
    endpoint: its key, a change of it and a payment failure on it start no
    read, and the state stays unknown, never low."""
    env = await providers_env(anthropic_api_key=KEY, openrouter_api_key="")
    component = env.component
    watcher = component.credits
    assert watcher is not None
    kicks: list[bool] = []
    monkeypatch.setattr(watcher, "kick", lambda: kicks.append(True))
    await watcher.check()
    assert env.fake.seen == []
    assert watcher.low_state is None
    assert not watcher.low
    assert watcher.status() is None
    component._credits_on_settings(frozenset({"api_key.anthropic"}))
    component._payment_required("anthropic")
    assert kicks == []
    component._credits_on_settings(frozenset({"api_key.openrouter"}))
    component._payment_required("openrouter")
    assert kicks == [True, True]


async def test_a_402_on_anthropic_does_not_kick_the_openrouter_watcher(
    providers_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = await _env(providers_env)
    watcher = env.component.credits
    assert watcher is not None
    kicks: list[bool] = []
    monkeypatch.setattr(watcher, "kick", lambda: kicks.append(True))
    env.fake.reply(
        route("anthropic", MESSAGES),
        Reply(
            status=402,
            json_body={
                "type": "error",
                "error": {"type": "billing_error", "message": "no credit"},
            },
        ),
    )
    metered = env.component.chat_model("anthropic", MODEL, agent_id="a1")
    with pytest.raises(Exception):  # noqa: B017 - the class is Pydantic AI's
        await Agent(metered).run("Colour?")
    assert kicks == []
    [row] = await env.calls()
    assert row["status"] == "error"
