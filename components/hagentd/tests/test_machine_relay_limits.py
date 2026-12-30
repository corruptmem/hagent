"""TASK-292.44: the reservation of a relayed call covers what the provider can bill:
the output limit is in the request, ``n`` counts, and a stream has its usage."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx2
import pytest
from hagent_app.providers import relay as relay_module
from hagent_app.providers.openrouter_prices import ListFacts, parse_list_facts
from hagent_app.providers.output_limits import most_output, output_limits
from hagent_app.providers.prices import TokenUsage

# These names are fixtures.
from test_machine_models import (  # noqa: F401
    KEYS,
    Env,
    _chat_reply,
    _json,
    make_env,
    place,
)

type MakeEnv = Callable[..., Awaitable[Env]]

MESSAGE = {"role": "user", "content": "Name a colour."}
CHAT = "/llm/openai/v1/chat/completions"
RESPONSES = "/llm/openai/v1/responses"
MESSAGES = "/llm/anthropic/v1/messages"
SURFACES = {
    "openai-chat": (CHAT, "openai/gpt-5.2", "max_completion_tokens"),
    "openrouter-chat": (CHAT, "openrouter/openai/gpt-5.2", "max_tokens"),
    "openai-responses": (RESPONSES, "openai/gpt-5.2", "max_output_tokens"),
    "openrouter-responses": (
        RESPONSES,
        "openrouter/openai/gpt-5.2",
        "max_output_tokens",
    ),
    "anthropic-messages": (MESSAGES, "claude-opus-5-5", "max_tokens"),
}
NAMES = {"max_tokens", "max_completion_tokens", "max_output_tokens"}


def _body(path: str, model: str, **extra: Any) -> dict[str, Any]:
    content = {"input": "Hi"} if path == RESPONSES else {"messages": [MESSAGE]}
    return {"model": model, **content, **extra}


async def _send(env: Env, path: str, model: str, **extra: Any) -> dict[str, Any]:
    env.upstream.reply = lambda _r: _json(200, _chat_reply())
    status, raw, _ = await env.call("POST", path, _body(path, model, **extra))
    assert status == 200, raw
    sent: dict[str, Any] = env.upstream.body()
    return sent


async def _output_reserved(env: Env, path: str, model: str, sent: Any) -> int:
    """The output tokens in the reservation of the last call."""
    provider, _, name = model.partition("/")
    if not name:
        provider, name = "anthropic", model
    meter = env.providers.component.meter
    zero = meter.prices.cost(provider, name, TokenUsage()).usd
    one = meter.prices.cost(provider, name, TokenUsage(output_tokens=1000)).usd - zero
    size = len(json.dumps(sent, separators=(",", ":")))
    asked = size // relay_module.CHARS_PER_TOKEN + 1
    given = meter.prices.cost(provider, name, TokenUsage(input_tokens=asked)).usd
    reserved = int((await env.rows())[-1]["reserved_pusd"])
    return round((reserved / 1e12 - float(given)) / float(one) * 1000)


@pytest.mark.parametrize("name", SURFACES)
@pytest.mark.parametrize("asked", [{}, None], ids=["absent", "null"])
async def test_a_call_with_no_output_limit_gets_the_reserved_one(
    make_env: MakeEnv, name: str, asked: Any
) -> None:
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=50.0)
    path, model, field = SURFACES[name]
    extra = {} if asked == {} else {field: None}
    sent = await _send(env, path, model, **extra)
    assert {n: sent[n] for n in NAMES & set(sent)} == {field: 32_000}
    assert await _output_reserved(env, path, model, sent) == 32_000


@pytest.mark.parametrize("name", SURFACES)
async def test_the_output_limit_of_the_program_stays(
    make_env: MakeEnv, name: str
) -> None:
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=50.0)
    path, model, field = SURFACES[name]
    sent = await _send(env, path, model, **{field: 77})
    assert {n: sent[n] for n in NAMES & set(sent)} == {field: 77}
    assert await _output_reserved(env, path, model, sent) == 77


@pytest.mark.parametrize("value", [0, -5, "9000", 1.5, True])
async def test_an_output_limit_that_is_no_count_is_refused(
    make_env: MakeEnv, value: Any
) -> None:
    env = await make_env()
    body = _body(CHAT, "openai/gpt-5.2", max_completion_tokens=value)
    status, raw, _ = await env.call("POST", CHAT, body)
    assert status == 403
    assert "max_completion_tokens" in json.loads(raw)["error"]["message"]
    assert env.upstream.seen == []


async def test_a_small_budget_gets_a_lower_limit(make_env: MakeEnv) -> None:
    """The limit goes down before a call is refused, and what the relay reserves is
    what the provider gets."""
    found = []
    for budget in (50.0, 0.5, 0.25, 0.08):
        env = await make_env(agent_daily_budget_usd=budget)
        sent = await _send(env, CHAT, "openai/gpt-5.2")
        limit = sent["max_completion_tokens"]
        assert await _output_reserved(env, CHAT, "openai/gpt-5.2", sent) == limit
        found.append(limit)
    assert found[0] == 32_000
    assert found[-1] == 4096
    assert found == sorted(found, reverse=True)
    assert len(set(found)) > 2


async def test_the_setting_is_the_least_limit(make_env: MakeEnv) -> None:
    env = await make_env(agent_daily_budget_usd=50.0, chat_max_output_tokens=50_000)
    sent = await _send(env, CHAT, "openai/gpt-5.2")
    assert sent["max_completion_tokens"] == 50_000


async def test_the_limit_is_above_the_thinking_budget(make_env: MakeEnv) -> None:
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=0.6)
    thinking = {"type": "enabled", "budget_tokens": 6000}
    sent = await _send(env, MESSAGES, "claude-opus-5-5", thinking=thinking)
    assert sent["max_tokens"] >= 6000 + 4096


@pytest.mark.parametrize("name", ["openai-chat", "openrouter-chat"])
async def test_the_reservation_counts_each_choice(make_env: MakeEnv, name: str) -> None:
    env = await make_env(agent_daily_budget_usd=50.0)
    path, model, field = SURFACES[name]
    sent = await _send(env, path, model, **{field: 1000, "n": 3})
    assert (sent["n"], sent[field]) == (3, 1000)
    assert await _output_reserved(env, path, model, sent) == 3000
    # The added limit is for each choice too.
    sent = await _send(env, path, model, n=2)
    limit = sent[field]
    assert await _output_reserved(env, path, model, sent) == 2 * limit


@pytest.mark.parametrize("most", [8192, 6000])
async def test_a_thinking_budget_with_no_room_for_an_answer_is_refused(
    make_env: MakeEnv, most: int
) -> None:
    env = await make_env(agent_daily_budget_usd=50.0)
    model = "anthropic/claude-sonnet-4.5"
    env.providers.component.catalogue.set_openrouter(
        {model: ListFacts(max_output=most)}
    )
    env.upstream.reply = lambda _r: _json(200, _chat_reply())
    body = _body(CHAT, f"openrouter/{model}", reasoning={"max_tokens": 8192})
    status, raw, _ = await env.call("POST", CHAT, body)
    assert status == 400, raw
    text = json.loads(raw)["error"]["message"]
    assert "8192" in text
    assert str(most) in text
    assert env.upstream.seen == []


async def test_a_call_that_only_fills_the_cache_keeps_its_zero(
    make_env: MakeEnv,
) -> None:
    """Anthropic writes the cache and makes no output."""
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=50.0)
    model = "claude-opus-5-5"
    mark = {"type": "ephemeral"}
    system = [{"type": "text", "text": "x" * 9000, "cache_control": mark}]
    sent = await _send(env, MESSAGES, model, max_tokens=0, system=system)
    assert sent["max_tokens"] == 0
    assert sent["system"] == system
    zero = (await env.rows())[-1]["reserved_pusd"]
    await _send(env, MESSAGES, model, max_tokens=1000, system=system)
    some = (await env.rows())[-1]["reserved_pusd"]
    prices = env.providers.component.meter.prices
    output = prices.cost("anthropic", model, TokenUsage(output_tokens=1000)).usd
    # The input of the two requests differs by some characters.
    assert some - zero == pytest.approx(float(output) * 1e12, rel=0.01)


@pytest.mark.parametrize("tier", [{}, {"service_tier": None}, {"service_tier": "auto"}])
@pytest.mark.parametrize("name", SURFACES)
async def test_openai_gets_the_standard_tier(
    make_env: MakeEnv, name: str, tier: dict[str, Any]
) -> None:
    """With no tier in the request, OpenAI takes the one of the project."""
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=50.0)
    path, model, _ = SURFACES[name]
    sent = await _send(env, path, model, **tier)
    if name.startswith("openai-"):
        assert sent["service_tier"] == "default"
    else:
        assert {k: v for k, v in sent.items() if k == "service_tier"} == tier


def test_the_steps_of_the_limit() -> None:
    def steps(least: int = 4096, **parts: Any) -> list[int]:
        given: dict[str, Any] = {"most": None, "room": None, "thinking": 0, **parts}
        return output_limits(least, **given)

    assert steps() == [32_000, 16_000, 8_000, 4096]
    assert steps(20_000) == [32_000, 20_000]
    assert steps(most=16_384) == [16_384, 16_000, 8_000, 4096]
    assert steps(most=2000) == [2000]
    assert steps(room=10_000) == [10_000, 8_000, 4096]
    # The size of the input is an estimate, so it never gives less than the setting.
    assert steps(room=-50) == [4096]
    assert steps(thinking=10_000)[-1] == 14_096


async def test_the_most_output_of_a_model(make_env: MakeEnv) -> None:
    env = await make_env()
    catalogue = env.providers.component.catalogue
    facts = parse_list_facts(
        {
            "data": [
                {"id": "v/a", "top_provider": {"max_completion_tokens": 9000}},
                {"id": "v/b", "top_provider": {"max_completion_tokens": None}},
                {"id": "v/c", "top_provider": None},
            ]
        }
    )
    assert facts["v/a"] == ListFacts(max_output=9000)
    catalogue.set_openrouter(facts)
    assert most_output(catalogue, "openrouter", "v/a") == 9000
    assert most_output(catalogue, "openrouter", "v/b") is None
    assert most_output(catalogue, "openrouter", "v/c") is None
    assert most_output(catalogue, "openrouter", "openai/gpt-4o-mini") == 16_384
    assert most_output(catalogue, "openai", "gpt-4o") == 16_384
    assert most_output(catalogue, "openai", "gpt-4") == 8192
    assert most_output(catalogue, "openai", "gpt-4-turbo") == 4096
    assert most_output(catalogue, "openai", "gpt-4.1-mini") is None
    assert most_output(catalogue, "openai", "gpt-5.2") is None


# ---------------------------------------------------------------- the usage chunk


def _chunk(**fields: Any) -> dict[str, Any]:
    return {"id": "c", "object": "chat.completion.chunk", "choices": [], **fields}


TEXT = 'say "choices":[] twice'
CHUNKS = [
    _chunk(choices=[{"index": 0, "delta": {"content": TEXT}}], usage=None),
    # An empty list of choices with no usage is not the usage chunk.
    _chunk(prompt_filter_results=[], usage=None),
    _chunk(choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}], usage=None),
]
USAGE = _chunk(usage={"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25})


class _Pieces(httpx2.AsyncByteStream):
    """A stream in parts of ``size`` bytes."""

    def __init__(self, data: bytes, size: int) -> None:
        self._parts = [data[i : i + size] for i in range(0, len(data), size)]

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for part in self._parts:
            yield part


def _sse(events: list[dict[str, Any]], end: str = "\n\n") -> bytes:
    lines = [f"data: {json.dumps(e)}{end}" for e in events]
    return "".join([*lines, f"data: [DONE]{end}"]).encode()


@pytest.mark.parametrize("size", [1, 7, 100_000])
@pytest.mark.parametrize("end", ["\n\n", "\r\n\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize(
    ("options", "sees"),
    [
        ({}, False),
        ({"stream_options": None}, False),
        ({"stream_options": {"include_usage": False}}, False),
        ({"stream_options": {"include_obfuscation": False}}, False),
        ({"stream_options": {"include_usage": True}}, True),
    ],
    ids=["absent", "null", "false", "other", "true"],
)
async def test_an_openai_chat_stream_always_has_its_usage(
    make_env: MakeEnv, options: dict[str, Any], size: int, end: str, *, sees: bool
) -> None:
    env = await make_env(agent_daily_budget_usd=5.0)
    data = _sse([*CHUNKS, USAGE], end)
    env.upstream.reply = lambda _r: httpx2.Response(
        200,
        stream=_Pieces(data, size),
        headers={"content-type": "text/event-stream"},
    )
    body = _body(CHAT, "openai/gpt-5.2", stream=True, **options)
    status, raw, _ = await env.call("POST", CHAT, body)
    assert status == 200
    asked = options.get("stream_options") or {}
    assert env.upstream.body()["stream_options"] == {**asked, "include_usage": True}
    assert raw == (data if sees else _sse(CHUNKS, end))
    [row] = await env.rows()
    assert (row["input_tokens"], row["output_tokens"]) == (20, 5)
    assert row["cost_source"] not in ("estimated", "none")


async def test_a_stream_that_breaks_gives_all_its_bytes(make_env: MakeEnv) -> None:
    """The end of a stream with no last empty line reaches the program."""
    env = await make_env(agent_daily_budget_usd=5.0)
    data = _sse(CHUNKS)[:-1]
    env.upstream.reply = lambda _r: httpx2.Response(
        200, content=data, headers={"content-type": "text/event-stream"}
    )
    body = _body(CHAT, "openai/gpt-5.2", stream=True)
    _, raw, _ = await env.call("POST", CHAT, body)
    assert raw == data


@pytest.mark.parametrize("model", ["openrouter/openai/gpt-5.2", "openai/gpt-5.2"])
async def test_only_an_openai_stream_gets_the_option(
    make_env: MakeEnv, model: str
) -> None:
    """OpenRouter always sends the usage, and an unstreamed answer has it."""
    env = await make_env(agent_daily_budget_usd=5.0)
    stream = model.startswith("openrouter")
    sent = await _send(env, CHAT, model, stream=stream)
    assert "stream_options" not in sent
