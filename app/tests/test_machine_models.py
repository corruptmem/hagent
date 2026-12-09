"""TASK-210.4: the model paths of the machine channel (design-machine 5.1).

A machine calls a model with a stock SDK and a changed base URL. The
channel relays the call with the key of the app, meters it, and charges it
to the agent and to the budget pool of the machine harness. A refusal never
reaches the provider, and no key reaches the machine.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import aiohttp
import httpx2
import openai
import pytest
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.providers import relay as relay_module
from hagent_app.providers.config import PROVIDERS, Secret
from hagent_app.providers.meter import OperatorTurn, current_operator
from hagent_app.providers.relay import ModelRelay, RelayRefusal
from helpers.fake_incus import short_dir
from helpers.fake_providers import OPENAI_BASE, OPENAI_KEY, OPENROUTER_KEY
from helpers.providers_env import ProvidersEnv
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

StartEnv = Callable[..., Awaitable[ProvidersEnv]]
AGENT = "m" * 32
URL = "http://127.0.0.1:3180"
KEYS = (OPENAI_KEY, OPENROUTER_KEY, "sk-ant-test-SENTINEL-0003")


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
            return Env(env, upstream, sock)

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
    text = 'data: {"choices": [{"delta": {"content": "x"}}]}\n\ndata: [DONE]\n\n'
    env.upstream.reply = lambda _r: httpx2.Response(
        200, content=text.encode(), headers={"content-type": "text/event-stream"}
    )
    status, _, _ = await env.call(
        "POST",
        "/llm/openai/v1/chat/completions",
        {"model": "openai/gpt-4o-mini", "stream": True, "messages": []},
    )
    assert status == 200
    [row] = await env.rows()
    assert row["cost_source"] == "estimated"
    assert 0 < row["cost_pusd"] <= row["reserved_pusd"]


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


class _AnthropicKeys:
    def key(self, provider: str) -> Secret | None:
        return Secret(KEYS[2]) if provider == "anthropic" else None


class _Allow:
    def check_allowed(
        self, provider: str, model: str, agent_id: str | None, *, decision: bool = False
    ) -> None:
        del provider, model, agent_id, decision


async def test_the_anthropic_path_relays_messages_with_event_lines(
    providers_env: StartEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ``anthropic`` provider comes with TASK-195. The relay reads it
    through the provider interface; here a fake stands in for it."""
    monkeypatch.setattr(relay_module, "PROVIDERS", (*PROVIDERS, "anthropic"))
    upstream = Upstream()
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(upstream.handle))
    env = await providers_env(
        http_client=client,
        price_overrides={"anthropic:claude-test": {"input": 3, "output": 15}},
    )
    await env.db.run(lambda c: _agent_row(c, AGENT, "machine"))
    component = env.component
    relay = ModelRelay(
        checks=_Allow(),
        meter=component.meter,
        keys=_AnthropicKeys(),
        client=client,
        config=lambda: component._config,  # type: ignore[arg-type,return-value]
        catalogue=component.catalogue,
        allowed=lambda _k: ("*",),
        pins=lambda *_a: {},
    )
    events = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "usage": {
                        "input_tokens": 10,
                        "cache_read_input_tokens": 100,
                        "cache_creation_input_tokens": 50,
                        "output_tokens": 1,
                    }
                },
            },
        ),
        (
            "content_block_delta",
            {"type": "content_block_delta", "delta": {"text": "Hi"}},
        ),
        ("message_delta", {"type": "message_delta", "usage": {"output_tokens": 7}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    text = "".join(f"event: {n}\ndata: {json.dumps(d)}\n\n" for n, d in events)
    upstream.reply = lambda _r: httpx2.Response(
        200, content=text.encode(), headers={"content-type": "text/event-stream"}
    )
    async with short_dir() as folder:
        server = ChannelServer(lambda _a: _none(), ChannelServices(relay=lambda: relay))
        sock = folder / "a.sock"
        await server.open(AGENT, sock, None)
        try:
            channel = Env(env, upstream, sock)
            status, raw, headers = await channel.call(
                "POST",
                "/llm/anthropic/v1/messages?beta=true",
                {"model": "claude-test", "stream": True, "max_tokens": 64},
                headers={"x-api-key": "hagent", "anthropic-beta": "b1"},
            )
        finally:
            await server.close_all()
    assert status == 200
    assert raw.decode() == text
    _no_key(raw, headers)
    sent = upstream.seen[0]
    assert str(sent.url) == "https://api.anthropic.com/v1/messages"
    assert sent.headers["x-api-key"] == KEYS[2]
    assert sent.headers["anthropic-beta"] == "b1"
    assert "authorization" not in sent.headers
    [row] = await env.calls()
    assert (
        row["provider"],
        row["input_tokens"],
        row["cache_read_tokens"],
        row["cache_write_tokens"],
        row["output_tokens"],
    ) == ("anthropic", 160, 100, 50, 7)
    # Without the provider (before TASK-195), the model is not allowed.
    monkeypatch.setattr(relay_module, "PROVIDERS", ("openai", "openrouter"))
    with pytest.raises(RelayRefusal) as info:
        await relay.forward(
            "anthropic_messages", AGENT, {"model": "claude-test"}, {}, _NullWriter()
        )
    assert info.value.code == "model_not_allowed"


async def _none() -> dict[str, Any] | None:
    return {}


class _NullWriter:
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
            await relay.forward(
                "openai_chat",
                AGENT,
                {"model": "openai/gpt-4o-mini", "messages": []},
                {},
                _NullWriter(),
            )
    finally:
        current_operator.reset(token)
    assert info.value.code == "budget_spent"
    assert env.upstream.seen == []
    assert (
        Decimal(0)
        == (await env.providers.component.meter.budget_state(AGENT)).spent_usd
    )
