"""TASK-266.3: the checks of each inbox of a machine agent (nobody reads it, or
items build up), the counts of the inbox list, and the bound on the stored
ended events.

The tests use the real channel of the agent and move the clock of the inbox.
"""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta
from typing import Any

import pytest
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine.chat_api import MAX_COUNTED_INBOXES
from hagent_app.machine.inbox import Inbox, event_of
from hagent_app.machine.problems import (
    BEHIND_AGE,
    BEHIND_ITEMS,
    MAX_INBOX_PROBLEMS,
    UNREAD_AGE,
    Problem,
    first_problems,
)
from hagent_app.machine.trace_view import TurnFilter, list_turns
from hagent_app.router.models import InvocationRequest
from helpers.wait import wait_until

# These names are fixtures.
from test_machine_chat import Env
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_responses import Calls, _key, _model_call, calls  # noqa: F401
from test_machine_unread import _agent, _budget, _get, _put

LATER = UNREAD_AGE + timedelta(minutes=1)
LONG = BEHIND_AGE + timedelta(minutes=1)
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


async def test_the_operator_ends_the_warning_with_a_remove(chat_env: Env) -> None:
    env = chat_env
    agent = await _agent(env)
    receipt = await _inbox(env).add_event(
        agent.id, event_of({"name": "x", "inbox": BOX})
    )
    env.clock.shift += LATER
    assert await _found(env, agent.id) == [("inbox_not_read", BOX)]
    await _inbox(env).remove(agent.id, receipt.id)
    assert await _found(env, agent.id) == []


async def test_default_comes_first_and_a_loop_of_names_stays_short(
    chat_env: Env,
) -> None:
    env = chat_env
    agent = await _agent(env)
    for n in range(7):
        await _fill(env, agent.id, 1, f"box-{n}")
    await _put(env, agent.id)
    env.clock.shift += LATER
    assert await _found(env, agent.id) == [
        ("inbox_not_read", name) for name in ("default", "box-0", "box-1")
    ]
    last = (await _problems(env, agent.id))[-1]["message"]
    assert last.endswith("5 more inboxes have a problem.")


def test_the_list_of_problems_names_the_rest() -> None:
    found = [Problem("x", "Text.") for _ in range(MAX_INBOX_PROBLEMS + 1)]
    assert first_problems(found[:-1]) == found[:-1]
    assert first_problems([]) == []
    shown = first_problems(found)
    assert len(shown) == MAX_INBOX_PROBLEMS
    assert shown[-1].message == "Text. 1 more inbox has a problem."


@pytest.mark.parametrize("why", ["off", "moves", "stopped"])
async def test_no_inbox_warns_while_the_machine_does_not_work(
    chat_env: Env, why: str
) -> None:
    env = chat_env
    agent = await _agent(env)
    await _fill(env, agent.id, BEHIND_ITEMS)
    env.clock.shift += LONG
    assert await _found(env, agent.id) == [("inbox_not_read", BOX)]
    if why == "off":
        await env.h.agents.set_enabled(agent.id, False)
    elif why == "moves":
        env.machine._moves[agent.id] = "starting"
    else:

        def stopped(conn: sqlite3.Connection) -> None:
            with conn:
                conn.execute("UPDATE machine_state_marks SET running = 0")

        await env.ctx.db.run(stopped)
    assert await _found(env, agent.id) == []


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


async def test_a_long_lease_does_not_hide_a_build_up(chat_env: Env) -> None:
    """The lease hides that nobody reads, but the other items still wait."""
    env = chat_env
    agent = await _agent(env)
    await _fill(env, agent.id, BEHIND_ITEMS + 1)
    await env.read(agent.id, inbox=BOX, limit=1, lease=3600)
    env.clock.shift += LONG
    assert await _found(env, agent.id) == [("inbox_behind", BOX)]


async def test_a_burst_that_the_reader_clears_does_not_warn(chat_env: Env) -> None:
    env = chat_env
    agent = await _agent(env)
    # One old item, for example behind long work, and then a burst.
    await _fill(env, agent.id, 1)
    env.clock.shift += LONG
    await _fill(env, agent.id, 100)
    await env.read(agent.id, inbox=BOX, limit=1)
    await _fill(env, agent.id, 1)
    for _ in range(5):
        assert await _found(env, agent.id) == []
        env.clock.shift += timedelta(minutes=4)
        items = await env.read(agent.id, inbox=BOX, limit=20)
        await env.ack(agent.id, *(i["id"] for i in items))
    env.clock.shift += LONG
    await env.read(agent.id, inbox=BOX, limit=1)
    assert await _found(env, agent.id) == []


async def test_leased_items_are_no_build_up(chat_env: Env) -> None:
    """The default agent keeps items in a lease while its budget is spent. An
    item whose lease ended does not count either: a read took it."""
    env = chat_env
    agent = await _agent(env)
    await _fill(env, agent.id, BEHIND_ITEMS * 2, "default")
    await env.read(agent.id, limit=100, lease=3600)
    env.clock.shift += LONG
    assert await _found(env, agent.id) == []
    env.clock.shift += LONG
    await env.read(agent.id, limit=1)
    assert await _found(env, agent.id) == []


async def test_a_start_gives_the_reader_time(chat_env: Env) -> None:
    """Items came while the app or the machine did not run."""
    env = chat_env
    agent = await _agent(env)
    await _fill(env, agent.id, BEHIND_ITEMS + 5)
    env.clock.shift += timedelta(hours=8)
    _inbox(env).opened(agent.id)
    await env.read(agent.id, inbox=BOX, limit=1)
    assert await _found(env, agent.id) == []
    env.clock.shift += LONG
    await env.read(agent.id, inbox=BOX, limit=1)
    assert await _found(env, agent.id) == [("inbox_behind", BOX)]


async def test_a_spent_budget_is_no_build_up_and_hides_no_wrong_name(
    calls: Calls,
) -> None:
    env, _upstream, providers = calls
    agent = await _agent(env)
    _budget(providers, 0.0000001)
    assert await _model_call(env, agent.id, _key(agent)) == 402
    for name in ("default", BOX, "wrong"):
        await _fill(env, agent.id, BEHIND_ITEMS + 5, name)
    env.clock.shift += LONG
    # One program still reads ``sensors``. Nobody reads the two others.
    await env.read(agent.id, inbox=BOX, limit=1)
    assert await _found(env, agent.id) == [("inbox_not_read", "wrong")]
    # The budget is free: the readers get time to catch up.
    _budget(providers, 50.0)
    await env.read(agent.id, limit=1)
    await env.read(agent.id, inbox="wrong", limit=1)
    assert await _found(env, agent.id) == []
    env.clock.shift += LONG
    for name in ("default", BOX, "wrong"):
        await env.read(agent.id, inbox=name, limit=1)
    assert await _found(env, agent.id) == [
        ("inbox_behind", name) for name in ("default", BOX, "wrong")
    ]


# ------------------------------------------------------------- the counts


async def _list(env: Env, agent_id: str, query: str) -> dict[str, Any]:
    response = await env.api.get(f"/api/agents/{agent_id}/machine/inbox?{query}")
    assert response.status == 200
    found: dict[str, Any] = await response.json()
    return found


async def test_the_list_counts_the_waiting_items_of_each_inbox(chat_env: Env) -> None:
    env = chat_env
    agent, other = await _agent(env), await _agent(env)
    await _fill(env, other.id, 1, "secret")
    assert (await _list(env, agent.id, "state=waiting"))["inboxes"] == []
    await _fill(env, agent.id, 1, "a")
    await _fill(env, agent.id, 3)
    await _put(env, agent.id)
    # A leased item waits, and an ended one does not.
    (first, _second) = await env.read(agent.id, inbox=BOX, limit=2)
    await env.ack(agent.id, first["id"])
    expected = [
        {"inbox": "default", "waiting": 1},
        {"inbox": BOX, "waiting": 2},
        {"inbox": "a", "waiting": 1},
    ]
    for query in ("state=waiting&limit=1", "state=ended", ""):
        page = await _list(env, agent.id, query)
        assert (page["inboxes"], page["more_inboxes"]) == (expected, 0)
    for n in range(MAX_COUNTED_INBOXES):
        await _fill(env, agent.id, 1, f"loop-{n}")
    page = await _list(env, agent.id, "state=waiting")
    assert (len(page["inboxes"]), page["more_inboxes"]) == (MAX_COUNTED_INBOXES, 3)
    assert page["inboxes"][:2] == expected[:2]


async def test_the_running_count_is_about_default(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    handles = [
        await env.submit(InvocationRequest(agent.id, "invoke", data={}, inbox=name))
        for name in (BOX, "default")
    ]
    items = [(await env.read(agent.id, inbox=n, wait=25))[0] for n in (BOX, "default")]
    # Both invocations run, and the service has one of them.
    assert env.router.running_count(agent.id) == 1
    path = f"/inbox/{items[1]['id']}/result"
    assert (await env.call(agent.id, "POST", path, {"result": "x"}))[0] == 200
    await handles[1].result()
    await wait_until(lambda: env.router.running_count(agent.id) == 0)
    assert not handles[0].done()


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


async def test_a_merge_counts_for_the_bound(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A small item gets large data with a merge."""
    env = chat_env
    agent = await _agent(env)
    await _fill(env, agent.id, 1, "other")
    monkeypatch.setattr(inbox_rows, "MAX_ENDED_EVENT_BYTES", 60_000)
    monkeypatch.setattr(inbox_rows, "TRIM_STEP", 30_000)
    for _ in range(8):
        for data in (None, "x" * 20_000):
            fields = {"name": "m", "inbox": BOX, "merge": True, "data": data}
            await _inbox(env).add_event(agent.id, event_of(fields))
        (item,) = await env.read(agent.id, inbox=BOX)
        await env.ack(agent.id, item["id"])
    rows = await env.db("SELECT 1 FROM machine_inbox WHERE state = 'acked'")
    assert len(rows) <= 4


async def test_the_first_add_after_a_start_checks_the_bound(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent = await _agent(env)
    await _fill(env, agent.id, 3)
    items = await env.read(agent.id, inbox=BOX)
    await env.ack(agent.id, *(i["id"] for i in items))
    monkeypatch.setattr(inbox_rows, "MAX_ENDED_EVENT_BYTES", 0)
    await _fill(env, agent.id, 1)
    assert len(await env.db("SELECT 1 FROM machine_inbox")) == 4
    fresh = Inbox(env.ctx.db)
    await fresh.add_event(agent.id, event_of({"name": "x", "inbox": BOX}))
    states = await env.db("SELECT state FROM machine_inbox")
    assert [r["state"] for r in states] == ["queued", "queued"]


async def test_the_checks_read_only_the_indexes(chat_env: Env) -> None:
    """A row can have 64 KiB of data in front of its times."""
    env = chat_env
    agent = await _agent(env)
    await _fill(env, agent.id, BEHIND_ITEMS)
    plans: list[str] = []

    def run(conn: sqlite3.Connection) -> None:
        seen: list[str] = []
        conn.set_trace_callback(seen.append)
        inbox_rows.loads(conn, agent.id, env.clock(), BEHIND_ITEMS)
        inbox_rows.waiting_counts(conn, agent.id, 5)
        inbox_rows.excess_events(conn, agent.id)
        conn.set_trace_callback(None)
        for sql in seen:
            rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()
            plans.append(" / ".join(r["detail"] for r in rows))

    await env.ctx.db.run(run)
    assert len(plans) == 4
    assert all("COVERING INDEX machine_inbox_" in p for p in plans), plans
