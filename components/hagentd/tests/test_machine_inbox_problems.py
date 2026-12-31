"""TASK-266.3: the checks of each inbox of a machine agent (nobody reads it, or
items build up), the counts of the inbox list, and the bound on the stored
ended events.

The tests use the real channel of the agent and move the clock of the inbox.
"""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import pytest
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine.inbox import Inbox, event_of
from hagent_app.machine.problems import (
    BEHIND_AGE,
    BEHIND_ITEMS,
    UNREAD_AGE,
)
from hagent_app.machine.trace_view import TurnFilter, list_turns
from helpers.wait import wait_until

# These names are fixtures.
from test_machine_chat import Env
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_responses import OTHER, Calls, _model_call, calls  # noqa: F401
from test_machine_unread import _agent, _get, _put

LATER = UNREAD_AGE + timedelta(minutes=1)
BOX = "sensors"


def _inbox(env: Env) -> Inbox:
    assert env.machine.inbox is not None
    return env.machine.inbox


async def _fill(env: Env, agent_id: str, count: int, inbox: str = BOX) -> None:
    for n in range(count):
        await _inbox(env).add_event(
            agent_id, event_of({"name": f"e{n}", "inbox": inbox})
        )


async def _problems(env: Env, agent_id: str) -> list[dict[str, Any]]:
    """The problems of the two checks. The app of the tests has no model."""
    found = await _get(env, agent_id)
    codes = {"inbox_not_read", "inbox_behind"}
    return [p for p in found["problems"] if p["code"] in codes]


async def _found(env: Env, agent_id: str) -> list[tuple[str, str | None]]:
    return [(p["code"], p["inbox"]) for p in await _problems(env, agent_id)]


# --------------------------------------------------------------- no reader


async def test_an_inbox_that_nobody_reads_warns_with_its_name(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hagent_app.machine.inbox.ALIVE_SECONDS", 0.05)
    env = chat_env
    agent, other = await _agent(env), await _agent(env)
    await _fill(env, agent.id, 1, "sensor")
    # The readers of the other inboxes do not count, and ``default`` is healthy.
    poll = asyncio.create_task(env.read(agent.id, wait=60))
    await wait_until(lambda: (agent.id, "default") in _inbox(env)._polls)
    assert await _found(env, agent.id) == []
    env.clock.shift += LATER
    await env.read(agent.id, inbox=BOX)
    assert await _found(env, agent.id) == [("inbox_not_read", "sensor")]
    (problem,) = await _problems(env, agent.id)
    text = problem["message"]
    assert "the inbox sensor for" in text
    assert "The name can be wrong" in text
    assert await _found(env, other.id) == []
    # The first read ends it, also while the lease of the item runs.
    (item,) = await env.read(agent.id, inbox="sensor")
    assert await _found(env, agent.id) == []
    await env.ack(agent.id, item["id"])
    env.clock.shift += timedelta(hours=1)
    assert await _found(env, agent.id) == []
    poll.cancel()
    await asyncio.gather(poll, return_exceptions=True)


# ---------------------------------------------------------------- build-up


@pytest.mark.parametrize("inbox", [BOX, "default"])
async def test_items_that_build_up_warn_although_a_program_reads(
    chat_env: Env, inbox: str
) -> None:
    env = chat_env
    agent = await _agent(env)
    await _fill(env, agent.id, BEHIND_ITEMS + 2, inbox)
    since = env.clock()
    env.clock.shift += BEHIND_AGE - timedelta(minutes=1)
    (item,) = await env.read(agent.id, inbox=inbox, limit=1)
    assert await _found(env, agent.id) == []
    env.clock.shift += timedelta(minutes=2)
    await env.ack(agent.id, item["id"])
    assert await _found(env, agent.id) == [("inbox_behind", inbox)]
    (problem,) = await _problems(env, agent.id)
    assert f"reads the inbox {inbox}," in problem["message"]
    assert f"{BEHIND_ITEMS + 1} items wait" in problem["message"]
    assert "for 31 minutes or longer" in problem["message"]
    assert abs(datetime.fromisoformat(problem["since"]) - since) < timedelta(minutes=1)
    # The reader comes to the rest: the warning ends.
    await env.read(agent.id, inbox=inbox, limit=2)
    assert await _found(env, agent.id) == []


# ------------------------------------------------------------- the counts


async def _list(env: Env, agent_id: str, query: str) -> dict[str, Any]:
    response = await env.api.get(f"/api/agents/{agent_id}/machine/inbox?{query}")
    assert response.status == 200
    found: dict[str, Any] = await response.json()
    return found


# ------------------------------------------------------ the stored events


async def test_the_oldest_ended_events_go_past_the_bound(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    env = chat_env
    agent, other = await _agent(env), await _agent(env)
    inbox = _inbox(env)
    size = 2000

    async def add(owner: str, key: str) -> str:
        event = {"name": "x", "inbox": BOX, "key": key, "data": "x" * size}
        return (await inbox.add_event(owner, event_of(event))).id

    async def end(owner: str) -> list[str]:
        ids = [i["id"] for i in await env.read(owner, inbox=BOX, limit=100)]
        await env.ack(owner, *ids)
        return ids

    # A trigger item is no event. The events of another agent have their own bound.
    await _put(env, agent.id)
    (peer,) = await env.read(agent.id)
    await env.ack(agent.id, peer["id"])
    kept = await add(other.id, "k")
    await end(other.id)
    old = [await add(agent.id, f"old-{n}") for n in range(10)]
    # The newest one ends first, so it is the oldest ended one.
    leased = await env.read(agent.id, inbox=BOX, limit=100)
    for ident in reversed(old):
        env.clock.shift += timedelta(seconds=1)
        await env.ack(agent.id, ident)
    status, _posted = await env.call(
        agent.id,
        "POST",
        "/messages",
        {"text": "Done", "started_by": old[-1]},
        headers={"traceparent": leased[-1]["traceparent"]},
    )
    assert status == 201
    waiting = [await add(agent.id, f"wait-{n}") for n in range(10)]

    # Room for about 4 of the 10 ended events.
    row = size + 200 + inbox_rows.ROW_BYTES
    monkeypatch.setattr(inbox_rows, "MAX_ENDED_EVENT_BYTES", 4 * row)
    monkeypatch.setattr(inbox_rows, "TRIM_STEP", 3 * row - 1000)
    monkeypatch.setattr(inbox_rows, "TRIM_BATCH", 2)
    waiting += [await add(agent.id, f"more-{n}") for n in range(3)]
    rows = await env.db(
        "SELECT id FROM machine_inbox WHERE agent_id = ? AND kind = 'event'", agent.id
    )
    left = {f"inbox-{r['id']}" for r in rows}
    assert left == {*old[:4], *waiting}
    assert "deleted the oldest 6" in caplog.text
    assert await inbox.get(agent.id, peer["id"]) is not None
    assert await inbox.get(other.id, kept) is not None
    # The key of a deleted item is free, and the others still hold theirs.
    assert await add(agent.id, "old-0") == old[0]
    assert await add(agent.id, "old-9") not in {*old, *waiting}
    # The views of the operator work with no item.
    assert (await _list(env, agent.id, ""))["items"]
    response = await env.api.get(f"/api/agents/{agent.id}/machine/chat")
    assert response.status == 200
    texts = [e.get("text") for e in (await response.json())["entries"]]
    assert "Done" in texts
    found = await env.ctx.db.run(
        lambda c: list_turns(c, agent.id, TurnFilter(limit=50))
    )
    # The turn of the message stays, with no item.
    gone = [t for t in found["turns"] if t["item_id"] is None]
    assert [(t["kind"], t["state"]) for t in gone] == [(None, None)]
    assert (await env.call(agent.id, "GET", f"/inbox/{old[-1]}"))[0] == 404
