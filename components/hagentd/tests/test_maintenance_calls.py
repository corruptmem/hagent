"""The calls that were open when the maintenance mode began (TASK-288): the services of
HA on the channel, and the model calls. The mode counts each one (``RunGate``)."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp
import pytest
from hagent_app.maintenance import MaintenanceError
from hagent_app.providers import meter
from hagent_app.storage import transaction
from helpers.fake_providers import Reply, route
from helpers.providers_env import ProvidersEnv
from helpers.wait import wait_until
from pydantic_ai import Agent
from test_machine_ha import URL, Env, _auth, _result, _service_calls
from test_machine_ha import env as env  # noqa: PLC0414 - the fixture

StartEnv = Callable[..., Awaitable[ProvidersEnv]]
TURN_ON = "/ha/api/services/light/turn_on"
KITCHEN = {"entity_id": "light.kitchen"}


def _reserved(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM budget_reservations").fetchone()[0])


@pytest.fixture
def paused(env: Env, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    """Hold each service call just before it goes to HA."""
    waits, go = asyncio.Event(), asyncio.Event()
    send = env.h.client.call_service

    async def slow(*args: Any, **kwargs: Any) -> Any:
        waits.set()
        await go.wait()
        return await send(*args, **kwargs)

    monkeypatch.setattr(env.h.client, "call_service", slow)
    return waits, go


async def test_the_mode_waits_for_a_service_call(env: Env, paused: Any) -> None:
    waits, go = paused
    call = asyncio.create_task(env.call("POST", TURN_ON, KITCHEN))
    await waits.wait()
    env.gate.seal()
    drain = asyncio.create_task(env.gate.drain(10))
    await asyncio.sleep(0.05)
    assert not drain.done()
    go.set()
    assert await drain == 0
    assert (await call)[0] == 200
    assert len(_service_calls(env)) == 1


async def test_a_cancelled_service_call_never_reaches_ha(env: Env, paused: Any) -> None:
    waits, go = paused
    call = asyncio.create_task(env.call("POST", TURN_ON, KITCHEN))
    await waits.wait()
    env.gate.seal()
    assert await env.gate.drain(0.05) == 0
    go.set()
    with pytest.raises(aiohttp.ClientError):
        await call
    assert _service_calls(env) == []


async def test_an_open_websocket_calls_no_service(env: Env) -> None:
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.ws_connect(f"{URL}/ha/api/websocket") as ws,
    ):
        await _auth(ws)
        command = {
            "type": "call_service",
            "domain": "light",
            "service": "turn_on",
            "target": KITCHEN,
        }
        await ws.send_json({"id": 1, **command})
        assert (await _result(ws, 1))["success"]
        assert len(_service_calls(env)) == 1
        env.gate.seal()
        await ws.send_json({"id": 2, **command})
        answer = await _result(ws, 2)
        assert not answer["success"]
        assert "maintenance mode" in answer["error"]["message"]
        assert len(_service_calls(env)) == 1
        # The connection itself is an open call: the drain ends it.
        drain = asyncio.create_task(env.gate.drain(0.05))
        assert (await ws.receive()).type in {
            aiohttp.WSMsgType.CLOSE,
            aiohttp.WSMsgType.CLOSED,
        }
        assert await drain == 0


async def test_a_model_call_that_waited_for_its_budget(
    providers_env: StartEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = await providers_env()
    env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    reserved, go = asyncio.Event(), asyncio.Event()
    reserve = meter.Meter.reserve

    async def slow(self: Any, *args: Any, **kwargs: Any) -> Any:
        found = await reserve(self, *args, **kwargs)
        reserved.set()
        await go.wait()
        return found

    monkeypatch.setattr(meter.Meter, "reserve", slow)
    chat = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    run = asyncio.create_task(Agent(chat).run("Colour?"))
    await reserved.wait()
    env.component.gate.seal()
    assert env.component.gate.inside("model") == 1
    go.set()
    with pytest.raises(MaintenanceError):
        await run
    assert env.fake.seen == []
    # It cost nothing and holds no budget.
    assert await env.calls() == []
    assert await env.reservations() == 0
    assert await env.component.gate.drain(1) == 0


async def test_a_cancel_in_the_reservation_holds_no_budget(
    providers_env: StartEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database wrote the reservation, but its answer is late. The mode cancels the
    call in this moment."""
    env = await providers_env()
    written, go = threading.Event(), threading.Event()
    # The worker thread stops after the commit and before the result.
    leave = transaction.__exit__

    def late(self: Any, *args: Any) -> None:
        leave(self, *args)
        if not written.is_set() and _reserved(self._conn):
            written.set()
            go.wait(20)

    monkeypatch.setattr(transaction, "__exit__", late)
    chat = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    run = asyncio.create_task(Agent(chat).run("Colour?"))
    assert await asyncio.to_thread(written.wait, 20)
    gate = env.component.gate
    gate.seal()
    drain = asyncio.create_task(gate.drain(0.05))
    await asyncio.sleep(0.3)
    # The call is still inside: the app does not know yet what the database did.
    assert gate.inside("model") == 1
    assert not drain.done()
    go.set()
    assert await drain == 0
    assert await env.reservations() == 0
    with pytest.raises(asyncio.CancelledError):
        await run
    assert env.fake.seen == []
    assert await env.calls() == []


async def test_an_open_model_answer_ends_before_the_mode(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    chat = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    gate = env.component.gate
    open_, never = asyncio.Event(), asyncio.Event()

    async def read() -> None:
        async with Agent(chat).run_stream("Colour?"):
            open_.set()
            await never.wait()

    task = asyncio.create_task(read())
    await wait_until(lambda: open_.is_set() or task.done())
    assert not task.done(), task.exception()
    gate.seal()
    assert gate.inside("model") == 1
    assert await gate.drain(0.05) == 0
    assert (await asyncio.gather(task, return_exceptions=True))[0] is not None
    # The cost of the cut answer is known.
    assert len(await env.calls()) == 1
    assert await env.reservations() == 0
