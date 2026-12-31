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
from hagent_app.providers.openrouter_prices import ListFacts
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
@pytest.mark.parametrize("asked", [{}], ids=["absent"])
async def test_a_call_with_no_output_limit_gets_the_reserved_one(
    make_env: MakeEnv, name: str, asked: Any
) -> None:
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=50.0)
    path, model, field = SURFACES[name]
    extra = {} if asked == {} else {field: None}
    sent = await _send(env, path, model, **extra)
    assert {n: sent[n] for n in NAMES & set(sent)} == {field: 32_000}
    assert await _output_reserved(env, path, model, sent) == 32_000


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


@pytest.mark.parametrize("size", [100_000])
@pytest.mark.parametrize("end", ["\r\n\r\n"], ids=["crlf"])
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
