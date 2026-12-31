"""TASK-292.12: the off switch ends the access of an agent at once, also while
its machine still runs."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import aiohttp
import pytest
from helpers.wait import WAIT_SECONDS, wait_until
from test_machine_harness import Env, _status
from test_machine_harness import env as env  # noqa: PLC0414 - the fixture
from test_radio_stream import FakeFeed

URL = "http://127.0.0.1:3180"
SCOPE = {
    "tools__radio": True,
    "tools__ha": {
        "read": {"all": True},
        "control": {"all": True},
        "services": {"any": True},
    },
}


class _Relay:
    """A provider that starts a stream and never ends it."""

    def __init__(self) -> None:
        self.calls = 0
        self.open = 0

    async def prepare(self, *_args: Any) -> Any:
        self.calls += 1
        return SimpleNamespace(size=1)

    async def send(self, _prepared: Any, writer: Any) -> None:
        await writer.start_stream(200, {"content-type": "text/event-stream"})
        self.open += 1
        try:
            await writer.write(b"data: {}\n\n")
            await asyncio.Event().wait()
        finally:
            self.open -= 1


@asynccontextmanager
async def _session(env: Env, agent_id: str) -> AsyncIterator[aiohttp.ClientSession]:
    sock: Path = env.root / "channels" / f"hagent-{agent_id}" / "hagent.sock"
    connector = aiohttp.UnixConnector(path=str(sock))
    async with aiohttp.ClientSession(connector=connector) as session:
        yield session


def _writes(env: Env) -> list[dict[str, Any]]:
    return env.h.ha.commands_of("call_service")


async def _agent(env: Env, **changes: Any) -> str:
    agent = await env.h.agent(kind="machine", **{**SCOPE, **changes})
    await wait_until(lambda: _status(env, agent.id) == "Running")
    await wait_until(lambda: not env.router._changes)
    return agent.id


@pytest.fixture
async def stuck(env: Env) -> AsyncIterator[Env]:
    """The machines of this environment do not stop."""
    assert env.fake is not None
    env.fake.stop_gate = gate = asyncio.Event()
    try:
        yield env
    finally:
        gate.set()


async def _service(session: aiohttp.ClientSession) -> tuple[int, dict[str, Any]]:
    async with session.post(
        f"{URL}/ha/api/services/light/turn_on", json={"entity_id": "light.kitchen"}
    ) as response:
        data = await response.json()
        return response.status, data if isinstance(data, dict) else {}


async def test_a_new_call_after_the_off_switch_reaches_nobody(stuck: Env) -> None:
    env = stuck
    agent_id = await _agent(env)
    relay = _Relay()
    env.machine._relay = relay  # type: ignore[assignment]
    async with _session(env, agent_id) as session:
        assert (await _service(session))[0] == 200
        done = len(_writes(env))
        assert done == 1
        await env.h.agents.set_enabled(agent_id, False)
        status, data = await _service(session)
        assert (status, data["error"]["code"]) == (403, "agent_off")
        for path, shape in (
            ("/llm/openai/v1/chat/completions", "agent_off"),
            ("/llm/anthropic/v1/messages", None),
        ):
            async with session.post(f"{URL}{path}", json={"model": "x"}) as response:
                assert response.status == 403
                assert response.headers["x-should-retry"] == "false"
                error = (await response.json())["error"]
                assert (error["type"], error.get("code")) == ("permission_error", shape)
        for path in ("/ha/api/states", "/self", "/inbox"):
            async with session.get(f"{URL}{path}") as response:
                assert response.status == 403
        async with session.post(f"{URL}/otel/v1/traces", data=b"") as response:
            assert response.status != 403
    assert _status(env, agent_id) == "Running"
    assert len(_writes(env)) == done
    assert relay.calls == 0


async def test_a_deleted_agent_reaches_nobody(stuck: Env) -> None:
    """The app refuses the call, or it already closed the channel."""
    env = stuck
    agent_id = await _agent(env)
    async with _session(env, agent_id) as session:
        assert (await _service(session))[0] == 200
        await env.h.agents.delete(agent_id)
        for _ in range(3):
            with suppress(aiohttp.ClientError):
                assert (await _service(session))[0] == 403
    assert _status(env, agent_id) == "Running"
    assert len(_writes(env)) == 1


async def test_the_off_switch_ends_the_open_requests(stuck: Env) -> None:
    env = stuck
    agent_id, other = await _agent(env), await _agent(env)
    relay = _Relay()
    env.machine._relay = relay  # type: ignore[assignment]
    feed = FakeFeed()
    assert env.machine.radio_streams is not None
    env.machine.radio_streams._feed = cast("Any", lambda: feed)
    async with _session(env, agent_id) as session, _session(env, other) as kept:
        sockets = [
            await s.ws_connect(f"{URL}/ha/api/websocket") for s in (session, kept)
        ]
        for ws in sockets:
            assert (await ws.receive_json())["type"] == "auth_required"
            await ws.send_json({"type": "auth", "access_token": "x"})
            assert (await ws.receive_json())["type"] == "auth_ok"
        radio = await session.get(f"{URL}/radio/stream")
        assert radio.status == 200
        model = await session.post(
            f"{URL}/llm/openai/v1/chat/completions", json={"model": "x"}
        )
        assert model.status == 200
        poll = asyncio.create_task(_end(session, f"{URL}/inbox?wait=50"))
        await wait_until(lambda: relay.open == 1 and len(feed.batch_listeners) == 1)
        # The WebSocket, the stream, the model call and the long poll.
        assert env.machine.channel is not None
        requests = env.machine.channel._requests
        await wait_until(lambda: len(requests.get(agent_id, ())) == 4)
        await env.h.agents.set_enabled(agent_id, False)
        async with asyncio.timeout(WAIT_SECONDS):
            message = await sockets[0].receive()
            assert message.type in {
                aiohttp.WSMsgType.CLOSE,
                aiohttp.WSMsgType.CLOSED,
                aiohttp.WSMsgType.ERROR,
            }
            for response in (radio, model):
                await _read_all(response)
            await poll
        assert (relay.open, feed.batch_listeners) == (0, [])
        assert _status(env, agent_id) == "Running"
        # The WebSocket of another agent stays.
        await sockets[1].send_json({"id": 1, "type": "ping"})
        assert (await sockets[1].receive_json())["type"] == "pong"
        await sockets[1].close()


async def _read_all(response: aiohttp.ClientResponse) -> None:
    with suppress(aiohttp.ClientError):
        await response.read()


async def _end(session: aiohttp.ClientSession, url: str) -> None:
    try:
        async with session.get(url) as response:
            await response.read()
    except aiohttp.ClientError:
        pass


async def test_a_switch_during_the_check_refuses_the_request(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check read "on" just before the switch."""
    agent_id = await _agent(env)
    channel = env.machine.channel
    assert channel is not None
    answers = [True, False]

    async def agent_on(_agent_id: str) -> bool:
        answer = answers.pop(0)
        if answer:
            await channel.cut(agent_id)
        return answer

    monkeypatch.setattr(
        channel, "_services", replace(channel._services, agent_on=agent_on)
    )
    async with _session(env, agent_id) as session:
        assert (await _service(session))[0] == 403
    assert (answers, _writes(env)) == ([], [])


async def test_an_agent_that_is_on_again_has_its_access(env: Env) -> None:
    agent_id = await _agent(env)
    await env.h.agents.set_enabled(agent_id, False)
    await wait_until(lambda: _status(env, agent_id) == "Stopped")
    await env.h.agents.set_enabled(agent_id, True)
    await wait_until(lambda: _status(env, agent_id) == "Running")
    async with _session(env, agent_id) as session:
        assert (await _service(session))[0] == 200
