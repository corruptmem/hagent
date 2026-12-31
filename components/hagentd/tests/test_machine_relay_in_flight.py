"""TASK-186: the relay sends a model call again while OpenRouter refuses it only for
the cost of the other open requests (HTTP 402, ``in_flight_budget_exhausted``). No
SDK retries a 402. The budget reservation stays during the waits."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

import httpx2
import openai
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from hagent_app.providers import relay as relay_module
from helpers.wait import polls
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

# These names are fixtures.
from test_machine_models import (  # noqa: F401
    AGENT,
    KEYS,
    URL,
    Env,
    _chat_reply,
    _json,
    make_env,
    place,
)

type MakeEnv = Callable[..., Awaitable[Env]]

PATH = "/llm/openai/v1/chat/completions"
BODY = {
    "model": "openrouter/openai/gpt-5.2",
    "messages": [{"role": "user", "content": "Name a colour."}],
}
REASON = "in_flight_budget_exhausted"


def _refused(reason: str = REASON, **headers: str) -> httpx2.Response:
    """The 402 of OpenRouter."""
    error = {
        "code": 402,
        "message": "This request requires more credits.",
        "metadata": {"reason": reason},
    }
    return httpx2.Response(402, json={"error": error}, headers=headers)


def _replies(*found: Callable[[], httpx2.Response]) -> Any:
    """One reply for each request. The last one stays."""
    queue = list(found)

    def reply(_request: httpx2.Request) -> httpx2.Response:
        return (queue.pop(0) if len(queue) > 1 else queue[0])()

    return reply


def _ok() -> httpx2.Response:
    return _json(200, _chat_reply(cost=0.001))


async def _env(make_env: MakeEnv, **options: Any) -> Env:
    return await make_env(
        openrouter_api_key=KEYS[1], agent_daily_budget_usd=5.0, **options
    )


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The waits of the relay, with no real time."""
    found: list[float] = []

    async def sleep(seconds: float) -> None:
        found.append(seconds)

    monkeypatch.setattr(relay_module, "_sleep", sleep)
    return found


async def test_the_relay_waits_for_retry_after_and_sends_again(
    make_env: MakeEnv, waits: list[float]
) -> None:
    env = await _env(make_env)
    env.upstream.reply = _replies(lambda: _refused(**{"retry-after": "7"}), _ok)

    status, raw, _ = await env.call("POST", PATH, BODY)

    assert status == 200
    assert json.loads(raw)["choices"][0]["message"]["content"] == "Blue."
    # Retry-After, plus at most half of it, in steps of the check.
    assert 7 <= sum(waits) <= 10.5
    first, second = env.upstream.seen
    assert first.content == second.content
    [row] = await env.rows()
    assert (row["status"], row["cost_source"]) == ("ok", "provider")
    assert await env.providers.reservations() == 0


async def test_a_stream_is_sent_again_before_its_first_byte(
    make_env: MakeEnv, waits: list[float]
) -> None:
    env = await _env(make_env)
    event = {"choices": [{"index": 0, "delta": {"content": "Blue."}}]}
    answer = f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n".encode()
    headers = {"content-type": "text/event-stream"}
    env.upstream.reply = _replies(
        _refused, lambda: httpx2.Response(200, content=answer, headers=headers)
    )

    status, raw, _ = await env.call("POST", PATH, {**BODY, "stream": True})

    assert (status, raw) == (200, answer)
    assert len(env.upstream.seen) == 2
    # No Retry-After: a backoff from 5 s, less at most half of it.
    assert 2.5 <= sum(waits) <= 5


async def test_the_reservation_stays_during_the_wait(
    make_env: MakeEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = await _env(make_env)
    env.upstream.reply = _replies(_refused, _ok)
    held: list[int] = []

    async def sleep(_seconds: float) -> None:
        held.append(await env.providers.reservations())

    monkeypatch.setattr(relay_module, "_sleep", sleep)

    status, _, _ = await env.call("POST", PATH, BODY)

    assert status == 200
    assert set(held) == {1}
    assert await env.providers.reservations() == 0
    assert len(await env.rows()) == 1


async def test_the_retries_run_out_and_the_reason_is_named(
    make_env: MakeEnv, waits: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    env = await _env(make_env)
    env.upstream.reply = _replies(lambda: _refused(**{"retry-after": "1"}))
    caplog.set_level(logging.WARNING)

    status, raw, headers = await env.call("POST", PATH, BODY)

    assert status == 402
    assert headers["retry-after"] == "1"
    error = json.loads(raw)["error"]
    assert error["message"].startswith(f"{REASON}: attempts 8, waited ")
    assert error["message"].endswith("This request requires more credits.")
    assert error["metadata"]["reason"] == REASON
    assert len(env.upstream.seen) == 8
    assert 7 <= sum(waits) <= 10.5
    [row] = await env.rows()
    assert (row["status"], row["cost_pusd"], row["cost_source"]) == (
        "error",
        0,
        "refused",
    )
    assert REASON in row["error"]
    assert await env.providers.reservations() == 0
    assert f"HTTP 402 {REASON}, no more retries after attempt 8" in caplog.text


@pytest.mark.parametrize("seconds", [31, 3600])
async def test_the_total_wait_is_bounded(
    make_env: MakeEnv,
    waits: list[float],
    monkeypatch: pytest.MonkeyPatch,
    seconds: int,
) -> None:
    """A wait above the rest of the total wait ends the call at once."""
    monkeypatch.setattr(relay_module, "IN_FLIGHT_WAIT_SECONDS", 30.0)
    env = await _env(make_env)
    env.upstream.reply = _replies(lambda: _refused(**{"retry-after": str(seconds)}))

    status, _, headers = await env.call("POST", PATH, BODY)

    assert (status, headers["retry-after"]) == (402, str(seconds))
    assert waits == []
    assert len(env.upstream.seen) == 1


async def test_many_short_waits_stop_at_the_total_wait(
    make_env: MakeEnv, waits: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(relay_module, "IN_FLIGHT_WAIT_SECONDS", 30.0)
    env = await _env(make_env)
    env.upstream.reply = _replies(lambda: _refused(**{"retry-after": "12"}))

    status, _, _ = await env.call("POST", PATH, BODY)

    assert status == 402
    assert 24 <= sum(waits) <= 30
    assert len(env.upstream.seen) == 3


@pytest.mark.parametrize(
    "reply",
    [
        lambda: _refused("insufficient_credits", **{"retry-after": "1"}),
        lambda: _json(402, {"error": {"code": 402, "message": "no credit"}}),
        lambda: httpx2.Response(402, content=b"no credit"),
    ],
    ids=["other-reason", "no-reason", "no-json"],
)
async def test_every_other_402_fails_at_once(
    make_env: MakeEnv, waits: list[float], reply: Callable[[], httpx2.Response]
) -> None:
    env = await _env(make_env)
    env.upstream.reply = _replies(reply)

    status, raw, _ = await env.call("POST", PATH, BODY)

    assert status == 402
    assert b"attempts" not in raw
    assert waits == []
    assert len(env.upstream.seen) == 1
    assert await env.providers.reservations() == 0


async def test_the_maintenance_mode_ends_the_wait(
    make_env: MakeEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = await _env(make_env)
    env.upstream.reply = _replies(lambda: _refused(**{"retry-after": "60"}), _ok)

    async def sleep(_seconds: float) -> None:
        env.providers.component.meter.gate.close()

    monkeypatch.setattr(relay_module, "_sleep", sleep)

    status, _, _ = await env.call("POST", PATH, BODY)

    assert status == 402
    assert len(env.upstream.seen) == 1
    assert await env.providers.reservations() == 0


async def test_an_agent_that_stops_in_the_wait_pays_nothing(
    make_env: MakeEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``cut`` cancels the call in the wait. No request is at the provider then."""
    env = await _env(make_env)

    async def on(_agent_id: str) -> bool:
        return True

    # ``cut`` knows the requests only with the check of the off switch.
    env.server._services = replace(env.server._services, agent_on=on)
    env.upstream.reply = _replies(_refused)
    waiting = asyncio.Event()

    async def sleep(_seconds: float) -> None:
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(relay_module, "_sleep", sleep)
    call = asyncio.create_task(env.call("POST", PATH, BODY))
    await waiting.wait()

    await env.server.cut(AGENT)
    with pytest.raises(Exception):  # noqa: B017 - the connection ends
        await call

    [row] = await env.rows()
    assert (row["cost_pusd"], row["cost_source"]) == (0, "refused")
    assert await env.providers.reservations() == 0


async def test_a_program_that_leaves_gets_no_more_requests(
    make_env: MakeEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = await _env(make_env)
    env.upstream.reply = _replies(lambda: _refused(**{"retry-after": "60"}), _ok)
    steps = 0
    waiting = asyncio.Event()
    release = asyncio.Event()

    async def sleep(_seconds: float) -> None:
        nonlocal steps
        steps += 1
        waiting.set()
        await release.wait()

    monkeypatch.setattr(relay_module, "_sleep", sleep)
    call = asyncio.create_task(env.call("POST", PATH, BODY))
    await waiting.wait()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    release.set()

    for _ in polls():
        if await env.rows():
            break
        await asyncio.sleep(0.01)
    assert steps == 1
    assert len(env.upstream.seen) == 1
    assert await env.providers.reservations() == 0


async def test_the_error_of_a_stock_sdk_names_the_reason(
    make_env: MakeEnv, waits: list[float]
) -> None:
    """The default agent puts the message of the error body into the error of
    its turn."""
    env = await _env(make_env)
    env.upstream.reply = _replies(_refused)
    http = openai.DefaultAsyncHttpxClient(
        transport=httpx2.AsyncHTTPTransport(uds=str(env.sock))
    )
    client = openai.AsyncOpenAI(
        base_url=f"{URL}/llm/openai/v1", api_key="hagent", http_client=http
    )
    model = OpenAIChatModel(
        "openrouter/openai/gpt-5.2", provider=OpenAIProvider(openai_client=client)
    )

    with pytest.raises(ModelHTTPError) as info:
        await Agent(model).run("Name a colour.")

    assert info.value.status_code == 402
    assert isinstance(info.value.body, dict)
    # With no Retry-After, the total wait ends the backoff before 8 attempts.
    sent = len(env.upstream.seen)
    assert sent < 8
    assert info.value.body["message"].startswith(f"{REASON}: attempts {sent},")
    # The SDK sends a 402 only once: every request came from the relay.
    assert len(await env.rows()) == 1


async def test_a_real_connection_sends_the_same_bytes_again() -> None:
    """The mock transport reads a body into memory. A real one reads the parts of
    the body again for each send."""
    seen: list[bytes] = []

    async def handle(request: web.Request) -> web.Response:
        seen.append(await request.read())
        return web.Response()

    app = web.Application()
    app.router.add_post("/", handle)
    data = b"x" * (relay_module.PART_BYTES * 2 + 1)
    async with TestServer(app) as server, httpx2.AsyncClient() as client:
        request = client.build_request(
            "POST",
            str(server.make_url("/")),
            content=relay_module._Parts(data),
            headers={"content-length": str(len(data))},
        )
        for _ in range(2):
            response = await client.send(request, stream=True)
            assert response.status_code == 200
            await response.aclose()
    assert seen == [data, data]
