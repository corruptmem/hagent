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
from typing import Any, NamedTuple

import aiohttp
import anthropic
import httpx2
import openai
import pytest
from hagent_app.json_body import InlineBody
from hagent_app.json_media import Family
from hagent_app.machine import bodies as bodies_module
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.providers.meter import OperatorTurn, current_operator
from hagent_app.providers.prices import PriceTable, TokenUsage, to_pusd
from hagent_app.providers.relay import RelayRefusal
from helpers.fake_incus import short_dir
from helpers.fake_providers import (
    ANTHROPIC_BASE,
    OPENAI_BASE,
    OPENAI_KEY,
    OPENROUTER_KEY,
)
from helpers.providers_env import ProvidersEnv
from helpers.wait import WAIT_SECONDS, polls
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from test_allowed_models import _Settings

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


@pytest.mark.parametrize("path", ["chat/completions", "responses"])
async def test_the_decision_model_is_also_a_normal_model(
    make_env: Callable[..., Awaitable[Env]], path: str
) -> None:
    """TASK-281.6: an agent calls ``gpt-6-luna`` with the prices that came with the
    app, and a list of allowed models that names it. The list stops another model."""
    env = await make_env()
    settings: Any = _Settings(("openrouter/vendor/chat", "openai/gpt-6-luna"))
    env.providers.component._settings = settings
    usage = {"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100}
    reply = {"id": "r", "object": "response", "output": [], "usage": usage}
    if path == "chat/completions":
        reply = _chat_reply()
        usage = {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100}
        reply["usage"] = usage
    env.upstream.reply = lambda _r: _json(200, reply)
    for model, wanted in (("gpt-6-luna", 200), ("gpt-4o-mini", 403)):
        body: dict[str, Any] = {"model": f"openai/{model}"}
        name, content = ("input", "Hi") if path == "responses" else ("messages", [])
        body[name] = content
        status, _, _ = await env.call("POST", f"/llm/openai/v1/{path}", body)
        assert status == wanted
    (sent,) = env.upstream.seen
    assert str(sent.url) == f"{OPENAI_BASE}/{path}"
    assert env.upstream.body()["model"] == "gpt-6-luna"
    (row,) = await env.rows()
    assert (row["agent_id"], row["model"]) == (AGENT, "gpt-6-luna")
    # USD 0.10 and 0.50 for a million tokens.
    assert row["cost_pusd"] == 1000 * 100_000 + 100 * 500_000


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


async def test_a_bad_body_is_a_bad_request_in_the_openai_shape(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env()
    for raw_body in (b"not json", b'{"model": "openai/gpt-4o-mini", "n": NaN}', b"[]"):
        status, raw, _ = await env.call(
            "POST", "/llm/openai/v1/chat/completions", raw=raw_body
        )
        assert status == 400
        assert json.loads(raw)["error"]["type"] == "invalid_request_error"
    assert env.upstream.seen == []


async def test_paths_outside_the_subset_are_not_supported(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env()
    status, raw, headers = await env.call("POST", "/llm/openai/v1/embeddings", {})
    assert status == 404
    assert json.loads(raw)["error"]["code"] == "not_supported"
    assert headers["x-should-retry"] == "false"
    status, raw, _ = await env.call("POST", "/llm/anthropic/v1/messages/count_tokens")
    assert status == 404
    assert json.loads(raw)["error"]["type"] == "not_found_error"


async def test_the_model_list_names_model_keys(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env()
    status, raw, _ = await env.call("GET", "/llm/openai/v1/models")
    assert status == 200
    ids = [m["id"] for m in json.loads(raw)["data"]]
    assert "openai/gpt-4o-mini" in ids
    assert all("/" in i for i in ids)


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


async def test_an_openrouter_error_passes_with_a_text_code(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env()
    env.upstream.reply = lambda _r: _json(
        429, {"error": {"code": 429, "message": "slow down"}}, **{"retry-after": "7"}
    )
    status, raw, headers = await env.call(
        "POST",
        "/llm/openai/v1/chat/completions",
        {"model": "openrouter/openai/gpt-4o-mini", "messages": []},
    )
    assert status == 429
    assert headers["retry-after"] == "7"
    assert json.loads(raw)["error"]["code"] == "429"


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


async def test_a_responses_stream_reads_the_usage_of_the_completed_event(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env()
    events: list[dict[str, Any]] = [
        {"type": "response.output_text.delta", "delta": "Blue"},
        {
            "type": "response.completed",
            "response": {"usage": {"input_tokens": 21, "output_tokens": 3}},
        },
    ]
    text = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    env.upstream.reply = lambda _r: httpx2.Response(
        200, content=text.encode(), headers={"content-type": "text/event-stream"}
    )
    status, raw, _ = await env.call(
        "POST",
        "/llm/openai/v1/responses",
        {"model": "gpt-4o-mini", "stream": True, "input": "Hi"},
    )
    assert status == 200
    assert raw.decode() == text
    assert str(env.upstream.seen[0].url) == f"{OPENAI_BASE}/responses"
    [row] = await env.rows()
    assert (row["input_tokens"], row["output_tokens"]) == (21, 3)
    assert row["cost_source"] == "price_table"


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


async def test_a_provider_5xx_passes_and_the_sdk_may_retry(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    """S1: a provider fault passes with its status and headers; only the
    errors of the channel carry x-should-retry: false."""
    env = await make_env()
    env.upstream.reply = lambda _r: _json(
        503, {"error": {"message": "overloaded"}}, **{"retry-after": "2"}
    )
    status, raw, headers = await env.call(
        "POST",
        "/llm/openai/v1/chat/completions",
        {"model": "openai/gpt-4o-mini", "messages": []},
    )
    assert status == 503
    assert headers["retry-after"] == "2"
    assert "x-should-retry" not in headers
    assert json.loads(raw)["error"]["message"] == "overloaded"
    # A hint of the provider passes as it is.
    env.upstream.reply = lambda _r: _json(
        500, {"error": {"message": "bad"}}, **{"x-should-retry": "true"}
    )
    status, _, headers = await env.call(
        "POST",
        "/llm/openai/v1/chat/completions",
        {"model": "openai/gpt-4o-mini", "messages": []},
    )
    assert (status, headers["x-should-retry"]) == (500, "true")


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


async def test_the_stock_openai_sdk_and_pydantic_ai_work_with_a_base_url(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env()
    env.upstream.reply = lambda _r: _json(200, _chat_reply())
    http = openai.DefaultAsyncHttpxClient(
        transport=httpx2.AsyncHTTPTransport(uds=str(env.sock))
    )
    client = openai.AsyncOpenAI(
        base_url=f"{URL}/llm/openai/v1", api_key="hagent", http_client=http
    )
    reply = await client.chat.completions.create(
        model="openai/gpt-4o-mini",
        messages=[{"role": "user", "content": "Name a colour."}],
    )
    assert reply.choices[0].message.content == "Blue."
    model = OpenAIChatModel(
        "openai/gpt-4o-mini", provider=OpenAIProvider(openai_client=client)
    )
    result = await Agent(model).run("Name a colour.")
    assert result.output == "Blue."
    # A budget refusal stops the SDK at once: 402 and no retry.
    env.providers.component.meter.set_agent_budgets({AGENT: 0.0})
    rows_before = len(env.upstream.seen)
    with pytest.raises(openai.APIStatusError) as info:
        await client.chat.completions.create(
            model="openai/gpt-4o-mini", messages=[{"role": "user", "content": "x"}]
        )
    assert info.value.status_code == 402
    assert len(env.upstream.seen) == rows_before
    await http.aclose()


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


async def test_the_anthropic_path_needs_the_key_of_the_provider(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env(anthropic_api_key="")
    status, raw, headers = await env.call(
        "POST",
        "/llm/anthropic/v1/messages",
        {"model": ANTHROPIC_MODEL, "max_tokens": 8, "messages": []},
    )
    assert status == 403
    assert json.loads(raw)["error"]["type"] == "permission_error"
    assert headers["x-should-retry"] == "false"
    assert env.upstream.seen == []


async def test_the_model_problem_names_the_cause_of_a_refusal(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    """``GET /self`` names the cause when the chat model is not callable
    (TASK-210.12). The relay gives it from the same checks as a call."""
    env = await make_env(anthropic_api_key="")
    relay = env.providers.component.relay()
    assert relay.model_problem("openai/gpt-4o-mini", AGENT) is None
    problem = relay.model_problem(f"anthropic/{ANTHROPIC_MODEL}", AGENT)
    assert problem is not None
    assert "anthropic is not set up" in problem
    assert relay.model_problem("openai/no-such-model-xyz", AGENT) is not None
    assert relay.model_problem("*", AGENT) is not None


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
SHORT = {"type": "ephemeral", "ttl": "5m"}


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


@pytest.mark.parametrize("stream", [False, True])
async def test_cache_writes_and_reads_have_their_own_prices(
    make_env: Callable[..., Awaitable[Env]], *, stream: bool
) -> None:
    """TASK-210.37: one call can write with two lifetimes."""
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=5.0)
    events = _anthropic_events()
    message = events[0][1]["message"]
    split = {"ephemeral_5m_input_tokens": 20, "ephemeral_1h_input_tokens": 30}
    message["usage"]["cache_creation"] = split
    if stream:
        env.upstream.reply = lambda _r: httpx2.Response(
            200,
            content=_sse(events).encode(),
            headers={"content-type": "text/event-stream"},
        )
    else:
        whole = {**message, "usage": {**message["usage"], "output_tokens": 7}}
        env.upstream.reply = lambda _r: _json(200, whole)
    body = _marked(SHORT, stream=stream)
    status, _, _ = await env.call("POST", "/llm/anthropic/v1/messages", body)
    assert status == 200
    # The provider gets each mark as the machine set it.
    assert env.upstream.body() == body
    [row] = await env.rows()
    tokens = [row[f"{n}_tokens"] for n in ("input", "cache_read", "cache_write")]
    assert tokens == [160, 100, 50]
    assert row["cost_pusd"] == _cost(new=10, read=100, short=20, long=30, output=7)
    assert (row["cache_lifetime"], row["cache_lifetime_sent"]) == ("1h", 1)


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


def _worst(request: httpx2.Request) -> httpx2.Response:
    """Each token of the estimate is a cache write, or uncached with no mark."""
    size = len(request.content) // 3 + 1
    marked = "cache_control" in json.loads(request.content)
    key = "cache_creation_input_tokens" if marked else "input_tokens"
    message = _anthropic_events()[0][1]["message"]
    usage: dict[str, Any] = {"input_tokens": 0, key: size, "output_tokens": 100}
    if marked and json.loads(request.content)["cache_control"].get("ttl") != "1h":
        usage["cache_creation"] = {"ephemeral_5m_input_tokens": size}
    return _json(200, {**message, "usage": usage})


def _rate_budget(body: dict[str, Any], rate: str) -> float:
    """A daily budget that has room for ``body`` at ``rate`` times the input
    price."""
    size = len(json.dumps(body, separators=(",", ":"))) // 3
    pusd = _cost(new=int(size * Decimal(rate)), output=100)
    return float(Decimal(pusd) / 10**12)


LONG = {"messages": [{"role": "user", "content": "How warm is it? " * 2000}]}


@pytest.mark.parametrize(
    ("rate", "lifetime", "mark"),
    [("2.1", "1h", HOUR), ("1.5", "5m", {"type": "ephemeral"}), ("1.1", None, None)],
)
async def test_a_small_budget_shortens_the_cache_lifetime(
    make_env: Callable[..., Awaitable[Env]],
    rate: str,
    lifetime: str | None,
    mark: dict[str, str] | None,
) -> None:
    """TASK-210.37: the price of the cache writes must not stop an agent for
    ever. On each new day, the same call would be too large for the budget."""
    body = _marked(HOUR, **LONG)
    budget = _rate_budget(body, rate)
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=budget)
    env.upstream.reply = _worst
    refused: list[str] = []
    relay = env.providers.component.relay()
    assert relay is not None
    relay.on_budget_refused = lambda *_: refused.append("refused")
    meter = env.providers.component.meter
    status, _, _ = await env.call("POST", "/llm/anthropic/v1/messages", body)
    assert status == 200
    # One call of the agent is one request to the provider.
    assert len(env.upstream.seen) == 1
    sent = env.upstream.body()
    assert (sent.get("cache_control"), sent["system"][0].get("cache_control")) == (
        mark,
        mark,
    )
    assert sent["messages"] == body["messages"]
    [row] = await env.rows()
    assert row["cache_lifetime"] == lifetime
    assert row["cost_pusd"] == row["reserved_pusd"] <= to_pusd(Decimal(str(budget)))
    assert not refused
    holds = "SELECT COUNT(*) FROM budget_holds"
    count = await env.providers.db.run(lambda c: c.execute(holds).fetchone()[0])
    assert count == 0

    # The next call has the configured lifetime when the budget has room again.
    meter.set_agent_budgets({AGENT: 100.0})
    await env.call("POST", "/llm/anthropic/v1/messages", body)
    assert env.upstream.body() == body
    assert len(env.upstream.seen) == 2


@pytest.mark.parametrize("payer", ["agent", "harness"])
async def test_a_call_that_fits_with_no_cache_lifetime_is_refused(
    make_env: Callable[..., Awaitable[Env]], payer: str
) -> None:
    """The budget stays a hard limit. The hold has the price with no cache."""
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=5.0)
    body = _marked(HOUR, **LONG)
    meter = env.providers.component.meter
    budget = _rate_budget(body, "0.9")
    if payer == "agent":
        meter.set_agent_budgets({AGENT: budget})
    else:
        meter.harness_budget = lambda _kind: budget
    status, raw, _ = await env.call("POST", "/llm/anthropic/v1/messages", body)
    assert status == 402
    assert not env.upstream.seen
    text = json.loads(raw)["error"]["message"]
    assert text.startswith("daily budget of")
    # The agent sees amounts only of its own budget.
    assert ("USD" in text) is (payer == "agent")
    [spent] = await meter.spent_budgets(AGENT)
    assert spent.needed_usd is not None
    plain = _rate_budget(body, "1")
    assert budget < float(spent.needed_usd) <= plain * 1.01


async def test_a_call_that_takes_the_rest_first_leaves_no_stop(
    make_env: Callable[..., Awaitable[Env]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another call reserves between the choice of the lifetime and the
    reservation. The refusal must not count the price of the longer lifetime."""
    body = _marked(HOUR, **LONG)
    budget = _rate_budget(body, "1.1")
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=budget)
    env.upstream.reply = _worst
    meter = env.providers.component.meter

    async def room(*_: Any) -> bool:
        return True

    with monkeypatch.context() as patch:
        patch.setattr(meter, "fits", room)
        status, _, _ = await env.call("POST", "/llm/anthropic/v1/messages", body)
        assert status == 402
    assert await meter.spent_budgets(AGENT) == []
    status, _, _ = await env.call("POST", "/llm/anthropic/v1/messages", body)
    assert status == 200


@pytest.mark.parametrize(
    ("fields", "lifetime", "rate"),
    [({}, "30m", "1.25"), ({"prompt_cache_options": {"ttl": "12h"}}, "12h", "2.5")],
)
async def test_the_reservation_covers_the_cache_writes_of_openai(
    make_env: Callable[..., Awaitable[Env]],
    fields: dict[str, Any],
    lifetime: str,
    rate: str,
) -> None:
    """GPT-5.6 and later cache with no mark, and a write costs more than an
    uncached token."""
    env = await make_env()
    reply = {"id": "resp_1", "object": "response", "output": []}
    used = {"input_tokens": 9, "output_tokens": 2}
    details = {"cached_tokens": 3, "cache_write_tokens": 6}
    used_all = {**used, "input_tokens_details": details}
    env.upstream.reply = lambda _r: _json(200, {**reply, "usage": used_all})
    model = "gpt-5.6-luna"
    body = {"model": f"openai/{model}", "input": "Hi", "max_output_tokens": 10}
    await env.call("POST", "/llm/openai/v1/responses", {**body, **fields})
    [row] = await env.rows()
    rates = PriceTable().cost("openai", model, TokenUsage()).rates
    assert rates is not None
    write = rates.input * Decimal(rate)
    size = len(env.upstream.seen[0].content) // 3 + 1
    expected = (size * write + 10 * rates.output) / 1_000_000
    assert row["reserved_pusd"] == to_pusd(expected)
    expected = (6 * write + 3 * rates.cache_read_rate + 2 * rates.output) / 1_000_000
    assert row["cost_pusd"] == to_pusd(expected)
    assert row["cache_lifetime"] == lifetime


@pytest.mark.parametrize("cut", ["provider", "no_delta"])
async def test_an_anthropic_stream_with_only_the_start_usage_is_an_estimate(
    make_env: Callable[..., Awaitable[Env]], cut: str
) -> None:
    """B2: the usage of message_start holds the input only. A stream that
    the provider cuts, or that ends with no message_delta, settles as an
    estimate with the streamed output."""
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=5.0)
    head = _sse(_anthropic_events(delta=False)).encode()

    async def broken() -> AsyncIterator[bytes]:
        yield head
        raise httpx2.ReadError("broken")

    env.upstream.reply = lambda _r: httpx2.Response(
        200,
        content=broken() if cut == "provider" else head,
        headers={"content-type": "text/event-stream"},
    )
    status, raw, _ = await env.call(
        "POST",
        "/llm/anthropic/v1/messages",
        {"model": ANTHROPIC_MODEL, "stream": True, "max_tokens": 4000},
    )
    assert status == 200
    assert raw.startswith(head)
    [row] = await env.rows()
    assert row["cost_source"] == "estimated"
    stats = json.loads(row["stream_stats"])
    assert (stats["events"], stats["parts"]) == (4, {"text": 1})
    assert stats["bytes"] == len(("Blue. " * 40).encode())
    # The start has the real input: 100 tokens from the cache, 50 written.
    assert stats["estimate"] == {"input_tokens": 160, "output_tokens": 60}
    assert row["cost_pusd"] == _cost(new=10, read=100, short=50, output=60)
    assert row["output_tokens"] == 0
    assert 0 < row["cost_pusd"] < row["reserved_pusd"]


async def _none() -> dict[str, Any] | None:
    return {}


class _NullWriter:
    def closed(self) -> bool:
        raise AssertionError

    async def read(self, parts: Any) -> tuple[bytearray, Any]:
        raise AssertionError

    async def raw(self, status: int, data: bytearray, headers: Any) -> None:
        raise AssertionError

    async def json(self, status: int, body: Any, headers: Any) -> None:
        raise AssertionError

    async def start_stream(self, status: int, headers: Any) -> None:
        raise AssertionError

    async def write(self, data: bytes) -> None:
        raise AssertionError


async def test_an_operator_turn_does_not_skip_the_budget(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    """design-machine 5.1: no operator-turn exemption for a machine."""
    env = await make_env(agent_daily_budget_usd=0.000001)
    relay = env.providers.component.relay()
    token = current_operator.set(OperatorTurn(AGENT))
    try:
        with pytest.raises(RelayRefusal) as info:
            prepared = await relay.prepare(
                "openai_chat",
                AGENT,
                InlineBody(
                    b'{"model": "openai/gpt-4o-mini", "messages": []}', "openai_chat"
                ),
                {},
            )
            await relay.send(prepared, _NullWriter())
    finally:
        current_operator.reset(token)
    assert info.value.code == "budget_spent"
    assert env.upstream.seen == []
    assert (
        Decimal(0)
        == (await env.providers.component.meter.budget_state(AGENT)).spent_usd
    )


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


class MediaCase(NamedTuple):
    name: str
    family: Family
    model: str
    attachment: str
    tokens: int
    long_history: bool = False


_MEDIA_CASES = [
    MediaCase("Small image", "openai_responses", "openai/gpt-6.3-astra", "icon", 2),
    MediaCase("Large image", "openai_chat", "openai/gpt-6.2-sol", "large_png", 1229),
    MediaCase(
        "Icon with history", "openai_responses", "openai/gpt-6.1-terra", "icon", 2, True
    ),
    MediaCase("Fixed low detail", "openai_chat", "openai/gpt-4o-mini", "icon", 2833),
    MediaCase(
        "Small image", "anthropic_messages", "anthropic/claude-opus-5-5", "icon", 4
    ),
    MediaCase(
        "Large image",
        "anthropic_messages",
        "anthropic/claude-opus-5-5",
        "large_png",
        1369,
    ),
    MediaCase(
        "Unknown sizing and context",
        "openai_chat",
        "openrouter/example/vision-next",
        "icon",
        2,
    ),
    MediaCase(
        "Claude via OpenRouter",
        "openai_responses",
        "openrouter/anthropic/claude-opus-5.5",
        "large_png",
        1369,
    ),
]


@pytest.fixture(scope="module")
def media_attachments() -> dict[str, str]:
    return {
        "icon": _png_base64(32, 32, level=9),
        "large_png": _png_base64(1024, 1024),
    }


@pytest.mark.parametrize(
    "case", _MEDIA_CASES, ids=lambda case: f"{case.model}-{case.name}"
)
async def test_relay_media_reservation_against_legacy(
    make_env: Callable[..., Awaitable[Env]],
    case: MediaCase,
    media_attachments: dict[str, str],
) -> None:
    provider, model = case.model.split("/", 1)
    # Deterministic prices also let the fixture exercise a new model before
    # the catalogue knows its context window or image sizing.
    env = await make_env(
        anthropic_api_key=KEYS[2],
        agent_daily_budget_usd=10.0,
        price_overrides={f"{provider}:{model}": {"input": 2, "output": 8}},
    )
    component = env.providers.component
    env.upstream.reply = lambda _r: _json(
        200, {"usage": {"input_tokens": 20, "output_tokens": 5}}
    )
    data = media_attachments[case.attachment]
    body = _image_body(case.family, data)
    body["model"] = case.model
    key = "input" if case.family == "openai_responses" else "messages"
    if case.family == "openai_chat" and model != "gpt-4o-mini":
        body[key][0]["content"][0]["image_url"]["detail"] = "auto"
    if case.attachment == "large_png" and case.family == "openai_responses":
        body[key][0]["content"][0]["detail"] = "high"
    if case.long_history:
        body[key].insert(0, {"role": "user", "content": "x" * 200_000})

    status, raw, _ = await env.call("POST", dict(_MEDIA_FAMILIES)[case.family], body)
    assert status == 200, raw
    sent = env.upstream.body()
    assert sent["model"] == model
    assert sent[key] == body[key]
    chars = len(json.dumps(sent))
    window = component.catalogue.context_window(provider, model)
    if model == "example/vision-next":
        assert window is None
    before = chars // 3 + 1
    file_bytes = len(base64.b64decode(data))
    after = (chars - len(data)) // 3 + 1 + case.tokens
    if window:
        before, after = min(before, window), min(after, window)
    if case.name == "Fixed low detail":
        assert after > before
    else:
        assert after <= before

    [row] = await env.rows()
    output = 1 if case.family == "anthropic_messages" else 16
    before_pusd = (2 * before + 8 * output) * 1_000_000
    assert row["reserved_pusd"] == (2 * after + 8 * output) * 1_000_000
    assert row["cost_pusd"] < row["reserved_pusd"]
    # Run with pytest -s to capture the measured table for the report.
    print(
        case.name,
        case.model,
        file_bytes,
        before,
        after,
        before_pusd,
        row["reserved_pusd"],
    )


@pytest.mark.parametrize(("family", "path"), _MEDIA_FAMILIES)
async def test_a_pdf_keeps_the_legacy_reservation(
    make_env: Callable[..., Awaitable[Env]], family: Family, path: str
) -> None:
    provider, model = (
        ("anthropic", ANTHROPIC_MODEL)
        if family == "anthropic_messages"
        else ("openai", "gpt-4o-mini")
    )
    env = await make_env(
        anthropic_api_key=KEYS[2],
        price_overrides={f"{provider}:{model}": {"input": 2, "output": 8}},
    )
    env.upstream.reply = lambda _r: _json(200, {"usage": {"input_tokens": 20}})
    # A one-page PDF large enough that a page-based estimate would discount it.
    stream = b"q Q\n" * 4096
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    xref = b"xref\n0 5\n0000000000 65535 f \n"
    for number, obj in enumerate(objects, 1):
        xref += b"%010d 00000 n \n" % len(pdf)
        pdf.extend(b"%d 0 obj\n" % number + obj + b"\nendobj\n")
    pdf += xref + b"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % len(
        pdf
    )
    data = base64.b64encode(pdf).decode()
    file = {"filename": "page.pdf", "file_data": data}
    part: dict[str, Any]
    if family == "anthropic_messages":
        part = {
            "type": "document",
            "source": {"type": "base64", "media_type": "application/pdf", "data": data},
        }
    elif family == "openai_chat":
        part = {"type": "file", "file": file}
    else:
        part = {"type": "input_file", **file}
    key = "input" if family == "openai_responses" else "messages"
    limit = "max_output_tokens" if family == "openai_responses" else "max_tokens"
    body = {"model": model, limit: 16, key: [{"role": "user", "content": [part]}]}
    if family != "anthropic_messages":
        body["service_tier"] = "default"
    status, raw, _ = await env.call("POST", path, body)
    assert status == 200, raw
    assert env.upstream.body() == body
    legacy = len(json.dumps(body)) // 3 + 1
    [row] = await env.rows()
    assert row["reserved_pusd"] == (2 * legacy + 8 * 16) * 1_000_000


@pytest.mark.parametrize("family", ["anthropic_messages", "openai_responses"])
async def test_attachments_in_tool_results_use_the_media_estimate(
    make_env: Callable[..., Awaitable[Env]],
    media_attachments: dict[str, str],
    family: Family,
) -> None:
    env = await make_env(
        anthropic_api_key=KEYS[2],
        agent_daily_budget_usd=0.03,
        price_overrides={
            "anthropic:claude-opus-5-5": {"input": 2, "output": 8},
            "openai:gpt-4o-mini": {"input": 2, "output": 8},
        },
    )
    env.upstream.reply = lambda _r: _json(
        200, {"usage": {"input_tokens": 20, "output_tokens": 5}}
    )
    body = _image_body(family, media_attachments["large_png"])
    if family == "anthropic_messages":
        parts = body["messages"][0]["content"]
        body["messages"][0]["content"] = [
            {"type": "tool_result", "tool_use_id": "t", "content": parts}
        ]
    else:
        [part] = body["input"][0]["content"]
        body["input"] = [
            {"type": "function_call_output", "call_id": "t", "output": [part]}
        ]
    status, raw, _ = await env.call("POST", dict(_MEDIA_FAMILIES)[family], body)
    assert status == 200, raw
    assert env.upstream.body() == body


async def test_a_recognized_image_with_no_size_uses_its_maximum_in_the_budget(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env(
        agent_daily_budget_usd=0.005,
        price_overrides={"openai:gpt-6.3-astra": {"input": 2, "output": 8}},
    )
    header = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16).decode()
    body = _image_body("openai_responses", header)
    body["model"] = "gpt-6.3-astra"
    body["input"][0]["content"][0]["detail"] = "high"
    status, _, _ = await env.call("POST", "/llm/openai/v1/responses", body)
    assert status == 402
    assert env.upstream.seen == []
