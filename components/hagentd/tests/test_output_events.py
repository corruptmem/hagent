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
