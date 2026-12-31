"""TASK-272: the event outputs. Each write fires one event in HA, one time.

The tests play the integration on the real link of ``test_link.py``.
"""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp
import pytest
from hagent_app.agents.models import Agent
from hagent_app.outputs.spec import parse_spec
from hagent_app.outputs.store import new_context_id
from hagent_app.tools.stores import StoreError
from helpers.wait import WAIT_SECONDS
from pydantic import ValidationError
from test_link import Env, receive, receive_type
from test_link import env as env  # noqa: PLC0414 - the fixture

BELL = {
    "key": "bell",
    "name": "Bell",
    "platform": "event",
    "event_types": ["ring", "knock"],
}


async def _agent(env: Env, **changes: Any) -> Agent:
    agent = await env.agent(**changes)
    await env.outputs.create(agent.id, "output", parse_spec(BELL).to_data())
    return agent


async def _connect(
    env: Env, revision: int | None = 21
) -> aiohttp.ClientWebSocketResponse:
    ws = await env.connect(revision=revision)
    assert (await receive(ws))["type"] == "hello"
    return ws


def _fire(
    env: Env, agent: Agent, value: Any = "ring", **attributes: Any
) -> asyncio.Task[dict[str, Any]]:
    return asyncio.create_task(
        env.outputs.fire(
            agent.id,
            "bell",
            value,
            context_id=new_context_id(),
            attributes=attributes,
        )
    )


async def _answer(
    ws: aiohttp.ClientWebSocketResponse, code: str | None = None, **more: Any
) -> dict[str, Any]:
    """Get the next event and answer it."""
    event = await receive_type(ws, "output_event")
    error = {"error": {"code": code, "message": "no"}} if code else {}
    message = {"type": "output_event_result", "id": event["id"], "ok": code is None}
    await ws.send_json({**message, **error, **more})
    return event


async def _before_event(ws: aiohttp.ClientWebSocketResponse) -> dict[str, Any]:
    """The event output in the last snapshot before the next event."""
    output: dict[str, Any] = {}
    while (message := await receive(ws))["type"] != "output_event":
        if message["type"] == "agent":
            [output] = message["agent"]["outputs"]
    return {"available": True, **output}


def _result(env: Env, code: str | None) -> dict[str, Any]:
    """The answer to the event that waits for one."""
    [ident] = [i for c in env.link._connections for i in c.fired]
    message = {"type": "output_event_result", "id": ident, "ok": code is None}
    return message if code is None else {**message, "error": {"code": code}}


async def _code(task: asyncio.Task[Any]) -> str:
    with pytest.raises(StoreError) as err:
        await task
    return err.value.code


async def _bell(env: Env, agent: Agent) -> dict[str, Any]:
    [row] = await env.outputs.link_outputs(agent.id)
    return row


@pytest.mark.parametrize(
    "bad",
    [
        {"event_types": []},
        {"event_types": ["a", "a"]},
        {"event_types": ["a"], "device_class": "doorbell"},
        {"device_class": "siren"},
        {"entity_category": "config"},
        {"unit": "W"},
    ],
)
def test_a_bad_event_spec_fails(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        parse_spec({**BELL, **bad})


async def test_an_event_fires_after_the_snapshot_that_has_its_output(env: Env) -> None:
    ws = await _connect(env)
    agent = await _agent(env)
    task = _fire(env, agent, "ring", door="front")
    seen: list[dict[str, Any]] = []
    while not seen or seen[-1]["type"] != "output_event":
        seen.append(await receive(ws))
    event = seen[-1]
    # The message before the event holds the entity, and it does not fire.
    [output] = seen[-2]["agent"]["outputs"]
    assert (output["key"], output["value"]) == ("bell", None)
    assert (event["agent_id"], event["key"]) == (agent.id, "bell")
    assert (event["event_type"], event["attributes"]) == ("ring", {"door": "front"})
    assert (await _bell(env, agent))["value"] is None
    await ws.send_json({"type": "output_event_result", "id": event["id"], "ok": True})
    result = await task
    row = await _bell(env, agent)
    assert (row["value"], row["attributes"]) == ("ring", {"door": "front"})
    assert row["value_at"] == result["at"] == event["at"]
    assert row["context_id"] == event["context_id"]


async def test_two_equal_events_are_two_events_in_order(env: Env) -> None:
    ws = await _connect(env)
    agent = await _agent(env)
    order = ["ring", "ring", "knock", "ring", "knock"]
    tasks = []
    for n, kind in enumerate(order):
        tasks.append(_fire(env, agent, kind, n=n))
        await asyncio.sleep(0)
    events = [await _answer(ws) for _ in order]
    await asyncio.gather(*tasks)
    assert [e["event_type"] for e in events] == order
    assert [e["attributes"]["n"] for e in events] == [0, 1, 2, 3, 4]
    assert len({e["id"] for e in events}) == len(order)
    [item] = await env.outputs.overview(agent.id)
    assert (item["value"], item["last"]["changed"]) == ("knock", True)


async def test_no_event_fires_again_after_a_reconnect(env: Env) -> None:
    ws = await _connect(env)
    agent = await _agent(env)
    task = _fire(env, agent)
    await _answer(ws)
    await task
    await ws.close()
    ws = await env.connect(revision=21)
    hello = await receive(ws)
    [output] = hello["agents"][0]["outputs"]
    assert output["value"] == "ring"
    # A new event is the only one that the new connection gets.
    task = _fire(env, agent, "knock")
    assert (await _answer(ws))["event_type"] == "knock"
    await task


@pytest.mark.parametrize("revision", [None, 20])
async def test_an_old_or_no_integration_gets_no_event(
    env: Env, revision: int | None
) -> None:
    agent = await _agent(env)
    assert await _code(_fire(env, agent)) == "ha_unavailable"
    ws = await env.connect(revision=revision)
    assert (await receive(ws))["agents"][0]["outputs"] == []
    assert await _code(_fire(env, agent)) == "ha_unavailable"
    assert (await _bell(env, agent))["value"] is None


@pytest.mark.parametrize(
    ("code", "found"),
    [
        ("entity_disabled", "entity_disabled"),
        ("not_ready", "not_ready"),
        ("invalid_event", "invalid_event"),
        ("unknown_output", "unknown_output"),
        # The app does not trust the integration.
        ("boom", "not_ready"),
    ],
)
async def test_a_refused_event_stores_nothing(env: Env, code: str, found: str) -> None:
    ws = await _connect(env)
    agent = await _agent(env)
    task = _fire(env, agent)
    await _answer(ws, code)
    assert await _code(task) == found
    row = await _bell(env, agent)
    assert (row["value"], row["value_at"]) == (None, None)
    [item] = await env.outputs.overview(agent.id)
    assert item["last"] is None


async def test_no_answer_is_an_unknown_delivery(env: Env) -> None:
    ws = await _connect(env)
    agent = await _agent(env)
    env.link.event_seconds = 0.1
    task = _fire(env, agent)
    event = await receive_type(ws, "output_event")
    assert await _code(task) == "delivery_unknown"
    assert (await _bell(env, agent))["value"] is None
    # A late answer, a second one and a strange one do nothing.
    for ident in (event["id"], event["id"], None, 5, "x"):
        await ws.send_json({"type": "output_event_result", "id": ident, "ok": True})
    env.link.event_seconds = 5.0
    task = _fire(env, agent, "knock")
    assert (await _answer(ws))["event_type"] == "knock"
    await task


async def test_a_lost_connection_ends_the_wait_at_once(env: Env) -> None:
    ws = await _connect(env)
    agent = await _agent(env)
    # The end of this time cannot be the end of the wait.
    env.link.event_seconds = 10 * WAIT_SECONDS
    task = _fire(env, agent)
    await receive_type(ws, "output_event")
    await ws.close()
    async with asyncio.timeout(WAIT_SECONDS):
        assert await _code(task) == "delivery_unknown"


async def test_the_newest_connection_gets_the_event(env: Env) -> None:
    old = await _connect(env)
    agent = await _agent(env)
    new = await _connect(env)
    task = _fire(env, agent)
    await _answer(new)
    await task
    await old.close()
    while (message := await old.receive()).type == aiohttp.WSMsgType.TEXT:
        assert "output_event" not in message.data


async def test_an_agent_that_ends_its_call_does_not_split_the_event(env: Env) -> None:
    ws = await _connect(env)
    agent = await _agent(env)
    task = _fire(env, agent)
    event = await receive_type(ws, "output_event")
    task.cancel()
    await asyncio.sleep(0)
    await ws.send_json({"type": "output_event_result", "id": event["id"], "ok": True})
    # The lock is free when the store has the event.
    async with asyncio.timeout(WAIT_SECONDS), env.outputs._lock(agent.id):
        assert (await _bell(env, agent))["value"] == "ring"


async def test_a_bad_event_never_reaches_ha(env: Env) -> None:
    ws = await _connect(env)
    agent = await _agent(env, guardrails={"max_output_changes": 2})
    for bad in ("melt", None, 1, ["ring"], "\ud800"):
        assert await _code(_fire(env, agent, bad)) == "invalid_value"
    for name in ("event_type", "event_types", "friendly_name"):
        assert await _code(_fire(env, agent, "ring", **{name: "x"})) == "invalid_value"
    # No other write path fires or changes an event output.
    with pytest.raises(StoreError) as err:
        await env.outputs.set_values(agent.id, {"bell": "ring"}, context_id="c")
    assert err.value.code == "invalid_value"
    for _ in range(2):
        task = _fire(env, agent)
        await _answer(ws)
        await task
    # Equal events count against the rate.
    assert await _code(_fire(env, agent)) == "rate_limited"


async def test_an_unavailable_event_output_fires_again(env: Env) -> None:
    ws = await _connect(env)
    agent = await _agent(env)
    outputs = env.outputs
    task = _fire(env, agent)
    await _answer(ws)
    await task
    first = await _bell(env, agent)
    result = await outputs.set_available(agent.id, "bell", available=False)
    assert result["changed"] == ["bell"]
    assert await _bell(env, agent) == {**first, "available": False}
    again = await outputs.set_available(agent.id, "bell", available=False)
    assert again["changed"] == []
    # HA fires no event of an unavailable entity. So the last snapshot before the
    # event already makes it available, with the old event.
    task = _fire(env, agent, "knock")
    assert await _before_event(ws) == {**first, "available": True}
    await ws.send_json(_result(env, None))
    await task
    row = await _bell(env, agent)
    assert row["value"] == "knock"
    assert "available" not in row


async def test_a_refused_event_leaves_the_output_available(env: Env) -> None:
    ws = await _connect(env)
    agent = await _agent(env)
    task = _fire(env, agent)
    await _answer(ws)
    await task
    first = await _bell(env, agent)
    await env.outputs.set_available(agent.id, "bell", available=False)
    task = _fire(env, agent, "knock")
    await _answer(ws, "not_ready")
    assert await _code(task) == "not_ready"
    # The last event is still the first one.
    assert await _bell(env, agent) == first


async def test_no_capable_integration_changes_nothing(env: Env) -> None:
    agent = await _agent(env)
    await env.outputs.set_available(agent.id, "bell", available=False)
    assert await _code(_fire(env, agent)) == "ha_unavailable"
    ws = await env.connect(revision=20)
    assert (await receive(ws))["type"] == "hello"
    assert await _code(_fire(env, agent)) == "ha_unavailable"
    assert (await _bell(env, agent))["available"] is False


async def test_unavailable_during_an_event_is_not_lost(env: Env) -> None:
    ws = await _connect(env)
    agent = await _agent(env)
    task = _fire(env, agent)
    await _before_event(ws)
    off = asyncio.create_task(
        env.outputs.set_available(agent.id, "bell", available=False)
    )
    await asyncio.sleep(0.05)
    await ws.send_json(_result(env, None))
    await task
    await off
    row = await _bell(env, agent)
    assert (row["value"], row["available"]) == ("ring", False)
