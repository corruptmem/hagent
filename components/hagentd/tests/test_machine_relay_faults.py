"""TASK-292.2: a relayed call that breaks. After the send, the provider can have done
the work, so the call costs an estimate. The relay has the time limits of the
settings."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, cast

import httpx2
import pytest
from hagent_app.machine.bodies import MAX_ANSWER_BYTES
from helpers.cpu import measure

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
CALLS: dict[str, tuple[str, dict[str, Any]]] = {
    "chat": (
        "/llm/openai/v1/chat/completions",
        {"model": "openai/gpt-5.2", "messages": [MESSAGE]},
    ),
    "responses": (
        "/llm/openai/v1/responses",
        {"model": "openai/gpt-5.2", "input": "Name a colour."},
    ),
    "decisions": (
        "/llm/openai/v1/decisions",
        {"model": "openai/gpt-6-luna", "input": "Hi", "questions": []},
    ),
    "messages": (
        "/llm/anthropic/v1/messages",
        {"model": "claude-opus-5-5", "max_tokens": 64, "messages": [MESSAGE]},
    ),
}


class _Broken(httpx2.AsyncByteStream):
    """An answer that ends with an error after its first bytes."""

    def __init__(self, error: Exception) -> None:
        self._error = error

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'{"id": '
        raise self._error


def _raises(error: Exception) -> Callable[[httpx2.Request], httpx2.Response]:
    def reply(_request: httpx2.Request) -> httpx2.Response:
        raise error

    return reply


def _breaks(error: Exception, status: int = 200) -> Any:
    headers = {"content-type": "application/json"}
    return lambda _r: httpx2.Response(status, stream=_Broken(error), headers=headers)


async def _call(env: Env, name: str, **extra: Any) -> tuple[int, Any, Any]:
    path, body = CALLS[name]
    status, raw, headers = await env.call("POST", path, {**body, **extra})
    return status, json.loads(raw)["error"], headers


@pytest.mark.parametrize("name", CALLS)
@pytest.mark.parametrize(
    "reply",
    [
        _raises(httpx2.ReadTimeout("slow")),
        _raises(httpx2.ReadError("reset")),
        _raises(httpx2.WriteError("reset")),
        _raises(httpx2.RemoteProtocolError("closed")),
        _breaks(httpx2.ReadTimeout("slow")),
        _breaks(httpx2.ReadError("reset")),
    ],
    ids=["timeout", "read", "write", "closed", "body-timeout", "body-read"],
)
async def test_a_call_that_breaks_after_the_send_costs_an_estimate(
    make_env: MakeEnv, name: str, reply: Any
) -> None:
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=5.0)
    env.upstream.reply = reply
    status, error, headers = await _call(env, name)
    assert status == 502
    # A retry of the SDK would pay a second time.
    assert headers["x-should-retry"] == "false"
    assert error["type"] == "api_error"
    assert "the connection to the provider failed" in error["message"]
    [row] = await env.rows()
    assert (row["status"], row["cost_source"]) == ("error", "estimated")
    assert row["cost_pusd"] > 0
    assert await env.providers.reservations() == 0


@pytest.mark.parametrize(
    "error",
    [
        httpx2.ConnectError("refused"),
        httpx2.ConnectTimeout("slow"),
        httpx2.PoolTimeout("full"),
    ],
    ids=lambda e: type(e).__name__,
)
async def test_a_call_that_never_left_the_app_costs_nothing(
    make_env: MakeEnv, error: Exception
) -> None:
    env = await make_env()
    env.upstream.reply = _raises(error)
    status, _, headers = await _call(env, "chat")
    assert (status, headers["x-should-retry"]) == (502, "false")
    [row] = await env.rows()
    assert (row["status"], row["cost_source"]) == ("error", "none")
    assert row["cost_pusd"] == 0


def _sse_answer(events: list[Any]) -> httpx2.Response:
    text = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
    headers = {"content-type": "text/event-stream"}
    return httpx2.Response(200, content=text.encode(), headers=headers)


@pytest.mark.parametrize("name", ["chat", "responses", "messages"])
@pytest.mark.parametrize("answer", ["stream", "error", "break"])
async def test_a_program_that_leaves_before_the_answer_starts(
    make_env: MakeEnv, name: str, answer: str
) -> None:
    """The provider has the request, so the call costs what a broken call costs. A
    refusal of the provider still costs nothing."""
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=5.0)
    sent, go = asyncio.Event(), asyncio.Event()

    async def reply(_request: httpx2.Request) -> httpx2.Response:
        sent.set()
        await go.wait()
        if answer == "break":
            message = "reset"
            raise httpx2.ReadError(message)
        if answer == "error":
            return _json(429, {"error": {"message": "slow down"}})
        return _sse_answer([{"type": "x"}])

    env.upstream.reply = cast("Any", reply)  # the transport awaits it
    path, body = CALLS[name]
    call = asyncio.create_task(env.call("POST", path, {**body, "stream": True}))
    await sent.wait()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    await asyncio.sleep(0.05)  # the server sees the end of the connection
    go.set()
    async with asyncio.timeout(10):
        while not (rows := await env.rows()):  # noqa: ASYNC110 - a table has no event
            await asyncio.sleep(0.01)
    [row] = rows
    if answer == "error":
        assert (row["cost_source"], row["cost_pusd"]) == ("refused", 0)
    else:
        assert row["cost_source"] == "estimated"
        assert row["cost_pusd"] > 0
    assert await env.providers.reservations() == 0


async def test_a_broken_error_answer_keeps_its_status(make_env: MakeEnv) -> None:
    """The provider refused the call, so it costs nothing."""
    env = await make_env()
    env.upstream.reply = _breaks(httpx2.ReadError("reset"), status=429)
    status, _, _ = await _call(env, "chat")
    assert status == 429
    [row] = await env.rows()
    assert (row["cost_source"], row["cost_pusd"]) == ("refused", 0)


def _slow(seconds: float, body: Any) -> Callable[[httpx2.Request], httpx2.Response]:
    """A provider that sends nothing for ``seconds``."""

    def reply(request: httpx2.Request) -> httpx2.Response:
        if request.extensions["timeout"]["read"] <= seconds:
            message = "slow"
            raise httpx2.ReadTimeout(message, request=request)
        return _json(200, body)

    return reply


@pytest.mark.parametrize("name", CALLS)
async def test_an_unstreamed_call_of_90_seconds_passes(
    make_env: MakeEnv, name: str
) -> None:
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=5.0)
    env.upstream.reply = _slow(90, _chat_reply())
    path, body = CALLS[name]
    status, raw, _ = await env.call("POST", path, body)
    assert status == 200, raw


@pytest.mark.parametrize(
    ("stream", "options", "read"),
    [
        # An unstreamed call sends nothing until its end.
        (False, {}, 900),
        (True, {}, 120),
        (False, {"chat_request_timeout_seconds": 300}, 300),
        (True, {"chat_read_timeout_seconds": 30}, 30),
        (
            True,
            {"chat_read_timeout_seconds": 90, "chat_request_timeout_seconds": 60},
            60,
        ),
    ],
)
async def test_the_time_limits_come_from_the_settings(
    make_env: MakeEnv, options: dict[str, Any], read: float, *, stream: bool
) -> None:
    env = await make_env(**options)
    env.upstream.reply = lambda _r: _json(200, _chat_reply())
    path, body = CALLS["chat"]
    await env.call("POST", path, {**body, "stream": stream})
    limits = env.upstream.seen[0].extensions["timeout"]
    assert (limits["read"], limits["connect"]) == (read, 10)


@pytest.mark.parametrize("size", [MAX_ANSWER_BYTES, MAX_ANSWER_BYTES + 1])
async def test_chat_reply_budget(make_env: MakeEnv, size: int) -> None:
    env = await make_env()
    data = json.dumps(_chat_reply()).encode().ljust(size)
    env.upstream.reply = lambda _: httpx2.Response(200, content=data)
    path, body = CALLS["chat"]
    samples = []
    for _ in range(3):
        with measure() as cpu:
            status, raw, _ = await env.call("POST", path, body)
        samples.append(cpu.loop)
        if size == MAX_ANSWER_BYTES:
            assert status == 200 and raw == data
        else:
            assert status == 413 and json.loads(raw)["error"]["code"] == "too_large"
            assert all(
                row["cost_source"] == "estimated" and row["cost_pusd"] > 0
                for row in await env.rows()
            )
            assert await env.providers.reservations() == 0
    assert min(samples) < 0.050, samples


async def test_dense_reply_reaches_the_machine(make_env: MakeEnv) -> None:
    env = await make_env()
    data = b'{"choices":[' + b"0," * 1_000_001 + b"0]}"
    env.upstream.reply = lambda _: httpx2.Response(200, content=data)
    path, body = CALLS["chat"]
    status, raw, _ = await env.call("POST", path, body)
    assert status == 200 and raw == data
    (row,) = await env.rows()
    assert row["cost_source"] == "estimated"
