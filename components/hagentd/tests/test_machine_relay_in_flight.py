"""TASK-186: the relay sends a model call again while OpenRouter refuses it only for
the cost of the other open requests (HTTP 402, ``in_flight_budget_exhausted``). No
SDK retries a 402. The budget reservation stays during the waits."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from typing import Any

import httpx2
import pytest
from hagent_app.providers import relay as relay_module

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


@pytest.mark.parametrize(
    ("reason", "after", "sent"),
    [
        # Each other 402 is final.
        ("insufficient_credits", "1", 1),
        # The provider asks for more than the longest wait.
        (REASON, "121", 1),
        # The attempts end.
        (REASON, "1", 8),
    ],
)
async def test_the_relay_gives_up(
    make_env: MakeEnv, waits: list[float], reason: str, after: str, sent: int
) -> None:
    env = await _env(make_env)
    env.upstream.reply = _replies(lambda: _refused(reason, **{"retry-after": after}))

    status, _, _ = await env.call("POST", PATH, BODY)

    assert status == 402
    assert len(env.upstream.seen) == sent
    assert bool(waits) == (sent > 1)
    [row] = await env.rows()
    assert (row["cost_pusd"], row["cost_source"]) == (0, "refused")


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


class _Stuck(httpx2.AsyncByteStream):
    """The body of a 402 that hangs in its read or in its close."""

    def __init__(self, where: str, stuck: asyncio.Event) -> None:
        self._where = where
        self._stuck = stuck

    async def __aiter__(self) -> AsyncIterator[bytes]:
        if self._where == "read":
            await self._hang()
        yield _refused().content

    async def aclose(self) -> None:
        if self._where == "close":
            await self._hang()

    async def _hang(self) -> None:
        self._stuck.set()
        await asyncio.Event().wait()


@pytest.mark.parametrize("where", ["read", "close"])
async def test_a_cut_while_the_refusal_is_read_pays_nothing(
    make_env: MakeEnv, where: str
) -> None:
    env = await _env(make_env)

    async def on(_agent_id: str) -> bool:
        return True

    env.server._services = replace(env.server._services, agent_on=on)
    stuck = asyncio.Event()
    env.upstream.reply = lambda _r: httpx2.Response(402, stream=_Stuck(where, stuck))
    call = asyncio.create_task(env.call("POST", PATH, BODY))
    await stuck.wait()

    await env.server.cut(AGENT)
    with pytest.raises(Exception):  # noqa: B017 - the connection ends
        await call

    [row] = await env.rows()
    assert (row["cost_pusd"], row["cost_source"]) == (0, "refused")
    assert await env.providers.reservations() == 0
