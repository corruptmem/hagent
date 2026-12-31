"""TASK-210.4: the model paths of the machine channel (design-machine 5.1).

A machine calls a model with a stock SDK and a changed base URL. The
channel relays the call with the key of the app, meters it, and charges it
to the agent and to the budget pool of the machine harness. A refusal never
reaches the provider, and no key reaches the machine.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sqlite3
import struct
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import aiohttp
import anthropic
import httpx2
import pytest
from hagent_app.json_media import Family
from hagent_app.machine import bodies as bodies_module
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.providers.prices import PriceTable, TokenUsage, to_pusd
from helpers.fake_incus import short_dir
from helpers.fake_providers import (
    ANTHROPIC_BASE,
    OPENAI_BASE,
    OPENAI_KEY,
    OPENROUTER_KEY,
)
from helpers.providers_env import ProvidersEnv
from helpers.wait import WAIT_SECONDS, polls

StartEnv = Callable[..., Awaitable[ProvidersEnv]]
AGENT = "m" * 32
URL = "http://127.0.0.1:3180"
KEYS = (OPENAI_KEY, OPENROUTER_KEY, "sk-ant-test-SENTINEL-KEY3")


@pytest.fixture(autouse=True, params=["app", "worker"])
def place(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Each test runs two times: the JSON steps of a body run in the app, as
    for a small body, or in the JSON worker, as for a large one. So each check
    holds in both places (TASK-210.35)."""
    if request.param == "worker":
        monkeypatch.setattr(bodies_module, "INLINE_BYTES", -1)
    return str(request.param)


@dataclass
class Upstream:
    """A fake provider: one reply function, and each request it got."""

    reply: Callable[[httpx2.Request], httpx2.Response] | None = None
    seen: list[httpx2.Request] = field(default_factory=list)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.seen.append(request)
        assert self.reply is not None
        return self.reply(request)

    def body(self, index: int = -1) -> Any:
        return json.loads(self.seen[index].content)


@dataclass
class Env:
    providers: ProvidersEnv
    upstream: Upstream
    sock: Path
    server: ChannelServer

    async def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
        raw: bytes | None = None,
    ) -> tuple[int, bytes, Any]:
        connector = aiohttp.UnixConnector(path=str(self.sock))
        data = raw if raw is not None else (None if body is None else json.dumps(body))
        async with (
            aiohttp.ClientSession(connector=connector) as session,
            session.request(
                method,
                URL + path,
                data=data,
                headers={"Authorization": "Bearer hagent", **(headers or {})},
            ) as response,
        ):
            return response.status, await response.read(), response.headers

    async def rows(self) -> list[dict[str, Any]]:
        return await self.providers.calls()


def _agent_row(conn: sqlite3.Connection, agent_id: str, kind: str) -> None:
    now = datetime.now(UTC).isoformat()
    with conn:
        conn.execute(
            "INSERT INTO agents (id, name, enabled, current_version, created_at,"
            " updated_at, kind) VALUES (?, ?, 1, 1, ?, ?, ?)",
            (agent_id, agent_id, now, now, kind),
        )


@pytest.fixture
async def make_env(
    providers_env: StartEnv,
) -> AsyncIterator[Callable[..., Awaitable[Env]]]:
    servers: list[ChannelServer] = []
    async with short_dir() as folder:

        async def make(**options: Any) -> Env:
            upstream = Upstream()
            client = httpx2.AsyncClient(transport=httpx2.MockTransport(upstream.handle))
            env = await providers_env(http_client=client, **options)
            await env.db.run(lambda c: _agent_row(c, AGENT, "machine"))

            async def facts(_agent_id: str) -> dict[str, Any] | None:
                return {}

            server = ChannelServer(facts, ChannelServices(relay=env.component.relay))
            servers.append(server)
            sock = folder / f"s{len(servers)}.sock"
            await server.open(AGENT, sock, None)
            return Env(env, upstream, sock, server)

        yield make
        for server in servers:
            await server.close_all()


def _chat_reply(cost: float | None = None) -> dict[str, Any]:
    usage: dict[str, Any] = {
        "prompt_tokens": 20,
        "completion_tokens": 5,
        "total_tokens": 25,
        "prompt_tokens_details": {"cached_tokens": 4},
    }
    if cost is not None:
        usage["cost"] = cost
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1,
        "model": "gpt-4o-mini",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "Blue."},
                "finish_reason": "stop",
            }
        ],
        "usage": usage,
    }


def _json(status: int, body: Any, **headers: str) -> httpx2.Response:
    return httpx2.Response(status, json=body, headers=headers)


def _no_key(raw: bytes, headers: Any) -> None:
    text = raw.decode() + json.dumps(dict(headers))
    for key in KEYS:
        assert key not in text
        assert key[-4:] not in text


# ------------------------------------------------------------- the paths


async def test_a_chat_call_goes_out_with_the_app_key_and_is_metered(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env()
    env.upstream.reply = lambda _r: _json(200, _chat_reply(), **{"x-request-id": "r1"})
    status, raw, headers = await env.call(
        "POST",
        "/llm/openai/v1/chat/completions",
        {
            "model": "openai/gpt-4o-mini",
            "messages": [{"role": "user", "content": "Hi"}],
        },
    )
    assert status == 200
    assert json.loads(raw)["choices"][0]["message"]["content"] == "Blue."
    assert headers["Hagent-Request"]
    assert headers["x-request-id"] == "r1"
    _no_key(raw, headers)
    sent = env.upstream.seen[0]
    assert str(sent.url) == f"{OPENAI_BASE}/chat/completions"
    assert sent.headers["authorization"] == f"Bearer {OPENAI_KEY}"
    assert env.upstream.body()["model"] == "gpt-4o-mini"
    [row] = await env.rows()
    assert (row["agent_id"], row["provider"], row["model"]) == (
        AGENT,
        "openai",
        "gpt-4o-mini",
    )
    assert (row["input_tokens"], row["cache_read_tokens"], row["output_tokens"]) == (
        20,
        4,
        5,
    )
    assert row["purpose"] == "machine"
    assert row["cost_pusd"] > 0
    # The call pays from the budget pool of the machine harness.
    meter = env.providers.component.meter
    pool = await meter.budget_state("harness:machine")
    assert pool.spent_usd > 0
    assert (await meter.budget_state("harness:pipeline")).spent_usd == 0


async def test_a_spent_budget_refuses_with_402_before_the_provider(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env(agent_daily_budget_usd=0.000001)
    env.upstream.reply = lambda _r: _json(200, _chat_reply())
    status, raw, headers = await env.call(
        "POST",
        "/llm/openai/v1/chat/completions",
        {"model": "openai/gpt-4o-mini", "messages": [{"role": "user", "content": "x"}]},
    )
    assert status == 402
    assert headers["x-should-retry"] == "false"
    error = json.loads(raw)["error"]
    assert (error["type"], error["code"]) == ("insufficient_quota", "budget_spent")
    assert env.upstream.seen == []
    assert await env.providers.reservations() == 0


async def test_an_unknown_model_never_reaches_the_provider(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env()
    env.upstream.reply = lambda _r: _json(200, _chat_reply())
    for model in ("openai/no-such-model-xyz", "anthropic/claude-x", "", None):
        status, raw, headers = await env.call(
            "POST",
            "/llm/openai/v1/chat/completions",
            {"model": model, "messages": []},
        )
        assert status in {400, 403}, model
        assert status == 400 or headers["x-should-retry"] == "false"
        assert json.loads(raw)["error"]["type"] in {
            "permission_error",
            "invalid_request_error",
        }
    assert env.upstream.seen == []


async def test_an_upstream_auth_error_hides_the_key(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env()
    echo = {
        "error": {"message": f"Incorrect API key provided: sk-...{OPENAI_KEY[-4:]}"}
    }
    env.upstream.reply = lambda _r: _json(401, echo)
    status, raw, headers = await env.call(
        "POST",
        "/llm/openai/v1/chat/completions",
        {"model": "openai/gpt-4o-mini", "messages": []},
    )
    assert status == 502
    assert headers["x-should-retry"] == "false"
    assert json.loads(raw)["error"]["code"] == "upstream_error"
    _no_key(raw, headers)
    [row] = await env.rows()
    assert (row["status"], row["cost_source"]) == ("error", "refused")


async def test_an_openrouter_stream_passes_unbuffered_with_its_cost_and_pins(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env()
    chunks = [
        {"id": "c", "provider": "OpenAI", "choices": [{"delta": {"content": "Bl"}}]},
        {"id": "c", "provider": "OpenAI", "choices": [{"delta": {"content": "ue"}}]},
        {
            "id": "c",
            "provider": "OpenAI",
            "choices": [],
            "usage": {"prompt_tokens": 9, "completion_tokens": 2, "cost": 0.000123},
        },
    ]
    text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    env.upstream.reply = lambda _r: httpx2.Response(
        200, content=text.encode(), headers={"content-type": "text/event-stream"}
    )
    status, raw, headers = await env.call(
        "POST",
        "/llm/openai/v1/chat/completions",
        {
            "model": "openrouter/anthropic/claude-sonnet-4.5",
            "stream": True,
            "messages": [{"role": "user", "content": "Hi"}],
        },
    )
    assert status == 200
    assert raw.decode() == text
    assert headers["Hagent-Request"]
    sent = env.upstream.body()
    assert sent["model"] == "anthropic/claude-sonnet-4.5"
    assert sent["session_id"] == f"hagent-{AGENT}-anthropic/claude-sonnet-4.5"
    assert sent["provider"] == {"order": ["anthropic"], "allow_fallbacks": False}
    assert env.upstream.seen[0].headers["authorization"] == f"Bearer {OPENROUTER_KEY}"
    [row] = await env.rows()
    assert row["cost_source"] == "provider"
    assert row["provider_cost_pusd"] == 123_000_000
    assert row["upstream"] == "OpenAI"


async def test_a_stream_without_usage_costs_an_estimate(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env()
    # The channel asks for the usage, but this stream ends without it.
    chunks = [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]},
        {"choices": [{"index": 0, "delta": {"content": "x" * 300}}]},
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "f", "arguments": "y" * 100},
                            }
                        ]
                    },
                }
            ]
        },
    ]
    text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    env.upstream.reply = lambda _r: httpx2.Response(
        200, content=text.encode(), headers={"content-type": "text/event-stream"}
    )
    body = {
        "model": "openai/gpt-4o-mini",
        "stream": True,
        "max_tokens": 4000,
        "messages": [],
    }
    status, _, _ = await env.call("POST", "/llm/openai/v1/chat/completions", body)
    assert status == 200
    assert env.upstream.body()["stream_options"] == {"include_usage": True}
    [row] = await env.rows()
    assert row["cost_source"] == "estimated"
    stats = json.loads(row["stream_stats"])
    # The shape of chat.py (TASK-110), so the trace view can show it.
    assert stats["streamed"] is True
    assert stats["events"] == 3
    assert stats["parts"] == {"text": 1, "tool-call": 1}
    assert 0 <= stats["first_event_s"] <= stats["last_event_s"]
    assert stats["silent_s"] >= 0
    # 300 + 1 (name) + 100 bytes, 4 bytes for each token.
    assert stats["bytes"] == 401
    assert stats["estimate"]["output_tokens"] == 101
    assert 0 < row["cost_pusd"] < row["reserved_pusd"]
    # The output part counts: the same call with no output costs less.
    env.upstream.reply = lambda _r: httpx2.Response(
        200, content=b"data: [DONE]\n\n", headers={"content-type": "text/event-stream"}
    )
    await env.call("POST", "/llm/openai/v1/chat/completions", body)
    _, empty = await env.rows()
    assert json.loads(empty["stream_stats"])["estimate"]["output_tokens"] == 0
    assert empty["cost_pusd"] < row["cost_pusd"]


async def test_a_machine_that_closes_a_stream_closes_the_upstream_stream(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    """S4: the machine closes the stream after the first chunk. The relay
    closes the upstream stream and records one estimated call."""
    env = await make_env()
    closed = asyncio.Event()
    first = b'data: {"choices": [{"delta": {"content": "Hello"}}]}\n\n'

    async def endless() -> AsyncIterator[bytes]:
        try:
            yield first
            for _ in range(2000):
                await asyncio.sleep(0.005)
                yield b'data: {"choices": [{"delta": {"content": "more"}}]}\n\n'
        finally:
            closed.set()

    env.upstream.reply = lambda _r: httpx2.Response(
        200, content=endless(), headers={"content-type": "text/event-stream"}
    )
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with aiohttp.ClientSession(connector=connector) as session:
        response = await session.post(
            URL + "/llm/openai/v1/chat/completions",
            json={"model": "openai/gpt-4o-mini", "stream": True, "messages": []},
            headers={"Authorization": "Bearer hagent"},
        )
        assert await response.content.readuntil(b"\n\n") == first
        response.close()
    await asyncio.wait_for(closed.wait(), WAIT_SECONDS)
    for _ in polls():
        rows = await env.rows()
        if rows:
            break
        await asyncio.sleep(0.01)
    [row] = rows
    assert row["cost_source"] == "estimated"
    assert json.loads(row["stream_stats"])["estimate"]["output_tokens"] > 0


@pytest.mark.parametrize(
    "extra",
    [
        {"models": ["openai/gpt-4o-mini", "anthropic/claude-opus-4"]},
        {"route": "fallback"},
    ],
)
async def test_an_openrouter_fallback_list_is_refused(
    make_env: Callable[..., Awaitable[Env]], extra: dict[str, Any]
) -> None:
    """S2: OpenRouter can serve another model from ``models``; the
    allowlist must hold."""
    env = await make_env()
    env.upstream.reply = lambda _r: _json(200, _chat_reply())
    status, raw, headers = await env.call(
        "POST",
        "/llm/openai/v1/chat/completions",
        {"model": "openrouter/openai/gpt-4o-mini", "messages": [], **extra},
    )
    assert status == 403
    assert json.loads(raw)["error"]["code"] == "model_not_allowed"
    assert headers["x-should-retry"] == "false"
    assert env.upstream.seen == []


# ---------------------------------------------------------- stock clients


# ------------------------------------------------------- Anthropic (TASK-195)

ANTHROPIC_MODEL = "claude-opus-5-5"


def _sse(events: list[tuple[str, dict[str, Any]]]) -> str:
    return "".join(f"event: {n}\ndata: {json.dumps(d)}\n\n" for n, d in events)


def _anthropic_events(*, delta: bool = True) -> list[tuple[str, dict[str, Any]]]:
    start = {
        "type": "message_start",
        "message": {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": ANTHROPIC_MODEL,
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {
                "input_tokens": 10,
                "cache_read_input_tokens": 100,
                "cache_creation_input_tokens": 50,
                "output_tokens": 1,
            },
        },
    }
    events: list[tuple[str, dict[str, Any]]] = [
        ("message_start", start),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "Blue. " * 40},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
    ]
    if delta:
        events += [
            (
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                    "usage": {"output_tokens": 7},
                },
            ),
            ("message_stop", {"type": "message_stop"}),
        ]
    return events


async def test_the_stock_anthropic_sdk_works_with_the_real_provider(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    """The Anthropic path with the provider of TASK-195 and the stock SDK."""
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=5.0)
    text = _sse(_anthropic_events())
    message = {
        "id": "msg_2",
        "type": "message",
        "role": "assistant",
        "model": ANTHROPIC_MODEL,
        "content": [{"type": "text", "text": "Blue."}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 12, "output_tokens": 3},
    }

    def reply(request: httpx2.Request) -> httpx2.Response:
        if json.loads(request.content).get("stream"):
            return httpx2.Response(
                200,
                content=text.encode(),
                headers={"content-type": "text/event-stream"},
            )
        return _json(200, message)

    env.upstream.reply = reply
    http = anthropic.DefaultAsyncHttpxClient(
        transport=httpx2.AsyncHTTPTransport(uds=str(env.sock))
    )
    client = anthropic.AsyncAnthropic(
        base_url=f"{URL}/llm/anthropic", api_key="hagent", http_client=http
    )
    try:
        reply_message = await client.messages.create(
            model=ANTHROPIC_MODEL,
            max_tokens=64,
            messages=[{"role": "user", "content": "Name a colour."}],
        )
        assert reply_message.content[0].text == "Blue."  # type: ignore[union-attr]
        async with client.messages.stream(
            model=ANTHROPIC_MODEL,
            max_tokens=64,
            messages=[{"role": "user", "content": "Name a colour."}],
            extra_headers={"anthropic-beta": "output-128k-2025-02-19"},
        ) as stream:
            streamed = await stream.get_final_message()
        assert streamed.content[0].text == "Blue. " * 40  # type: ignore[union-attr]
    finally:
        await http.aclose()
    for sent in env.upstream.seen:
        assert str(sent.url) == f"{ANTHROPIC_BASE}/v1/messages"
        assert sent.headers["x-api-key"] == KEYS[2]
        assert "authorization" not in sent.headers
    beta = env.upstream.seen[1].headers["anthropic-beta"]
    assert beta == "output-128k-2025-02-19"
    rows = await env.rows()
    assert [
        (
            r["provider"],
            r["input_tokens"],
            r["cache_read_tokens"],
            r["cache_write_tokens"],
            r["output_tokens"],
            r["cost_source"],
        )
        for r in rows
    ] == [
        ("anthropic", 12, 0, 0, 3, "price_table"),
        ("anthropic", 160, 100, 50, 7, "price_table"),
    ]


def _cost(*, new: int = 0, read: int = 0, short: int = 0, **other: int) -> int:
    """The price of a call in pico-USD. Anthropic bills a cache write of 5
    minutes (``short``) at 1.25 times the input rate, and one of 1 hour
    (``long``) at 2 times."""
    rates = PriceTable().cost("anthropic", ANTHROPIC_MODEL, TokenUsage()).rates
    assert rates is not None
    assert rates.cache_read_rate < rates.input
    total = (
        (new + short * Decimal("1.25") + other.get("long", 0) * 2) * rates.input
        + read * rates.cache_read_rate
        + other.get("output", 0) * rates.output
    )
    return to_pusd(total / 1_000_000)


HOUR = {"type": "ephemeral", "ttl": "1h"}


def _marked(last: dict[str, str] | None, **fields: Any) -> dict[str, Any]:
    """An Anthropic request with marks, as the default agent sends it."""
    system: dict[str, Any] = {"type": "text", "text": "You are a machine. " * 200}
    body: dict[str, Any] = {"system": [system], "model": ANTHROPIC_MODEL}
    if last is not None:
        system["cache_control"] = HOUR
        body["cache_control"] = last
    return {
        **body,
        "max_tokens": 100,
        "messages": [{"role": "user", "content": [{"type": "text", "text": "Hi"}]}],
        **fields,
    }


@pytest.mark.parametrize(
    ("last", "lifetime", "writes"),
    [(HOUR, "1h", "long"), (None, None, "new")],
)
async def test_the_reservation_covers_a_cold_cache(
    make_env: Callable[..., Awaitable[Env]],
    last: dict[str, str] | None,
    lifetime: str | None,
    writes: str,
) -> None:
    """TASK-210.37: a write of 1 hour costs 2 times the input rate. With no
    mark, for example from an older agent, the reservation stays as it was."""
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=5.0)
    body = _marked(last)
    key = "input_tokens" if last is None else "cache_creation_input_tokens"
    message = _anthropic_events()[0][1]["message"]

    def reply(request: httpx2.Request) -> httpx2.Response:
        """The worst reply: each token of the estimate is a write."""
        usage = {"input_tokens": 0, key: len(request.content) // 3 + 1}
        return _json(200, {**message, "usage": {**usage, "output_tokens": 100}})

    env.upstream.reply = reply
    await env.call("POST", "/llm/anthropic/v1/messages", body)
    [row] = await env.rows()
    assert row["cache_lifetime"] == lifetime
    cost = _cost(**{writes: row["input_tokens"]}, output=100)
    assert row["cost_pusd"] == row["reserved_pusd"] == cost


def _image_body(family: Family, data: str) -> dict[str, Any]:
    if family == "anthropic_messages":
        part = {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": data},
        }
        return {
            "model": ANTHROPIC_MODEL,
            "max_tokens": 1,
            "messages": [{"role": "user", "content": [part]}],
        }
    url = f"data:image/png;base64,{data}"
    part = (
        {"type": "image_url", "image_url": {"url": url, "detail": "low"}}
        if family == "openai_chat"
        else {"type": "input_image", "image_url": url, "detail": "low"}
    )
    return {
        "model": "gpt-4o-mini",
        "service_tier": "default",
        "max_tokens" if family == "openai_chat" else "max_output_tokens": 16,
        "messages" if family == "openai_chat" else "input": [
            {"role": "user", "content": [part]}
        ],
    }


_MEDIA_FAMILIES = [
    ("openai_chat", "/llm/openai/v1/chat/completions"),
    ("openai_responses", "/llm/openai/v1/responses"),
    ("anthropic_messages", "/llm/anthropic/v1/messages"),
]


def _png_base64(width: int = 256, height: int = 256, *, level: int = 0) -> str:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data))
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(height * (1 + 3 * width)), level=level))
        + chunk(b"IEND", b"")
    )
    return base64.b64encode(png).decode()


@pytest.mark.parametrize(("family", "path"), _MEDIA_FAMILIES)
async def test_the_image_reservation_fits_and_text_cannot_use_it(
    make_env: Callable[..., Awaitable[Env]], family: Family, path: str
) -> None:
    budget = 0.06 if family == "anthropic_messages" else 0.005
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=budget)
    env.upstream.reply = lambda _r: _json(200, _chat_reply())
    data = _png_base64()
    body = _image_body(family, data)
    status, raw, _ = await env.call("POST", path, body)
    assert status == 200, raw
    assert env.upstream.body() == body

    # A base64 string can contain ordinary text. A caller's MIME type and
    # content type labels alone cannot make that string cheap.
    text = "A message with no image data. " * 10_000
    fake = base64.b64encode(text.encode()).decode()
    status, _, _ = await env.call("POST", path, _image_body(family, fake))
    assert status == 402

    # A schema can describe media-shaped data. Its examples are still text.
    key = "input" if family == "openai_responses" else "messages"
    [message] = body[key]
    schema = {"type": "object", "examples": message["content"]}
    if family == "anthropic_messages":
        tool = {"name": "lookup", "input_schema": schema}
    elif family == "openai_responses":
        tool = {"type": "function", "name": "lookup", "parameters": schema}
    else:
        tool = {
            "type": "function",
            "function": {"name": "lookup", "parameters": schema},
        }
    text_body = {**body, key: [{"role": "user", "content": "Hello."}], "tools": [tool]}
    status, _, _ = await env.call("POST", path, text_body)
    assert status == 402
    assert len(env.upstream.seen) == 1
