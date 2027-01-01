"""TASK-266.1: the named inboxes of a machine agent, and the items that a
program in the machine adds.

The tests use the real channel of the agent.
"""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine.inbox import Inbox
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.migrations import before

# These names are fixtures.
from test_machine_chat import Env
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_unread import _agent, _get

VERSION = 20261224003600


async def _add(env: Env, agent_id: str, name: str, **fields: Any) -> tuple[int, Any]:
    body = {"name": name, **fields}
    return await env.call(agent_id, "POST", "/inbox/items", body)


async def _added(env: Env, agent_id: str, name: str, **fields: Any) -> str:
    status, body = await _add(env, agent_id, name, **fields)
    assert (status, body["created"], body["merged"]) == (201, True, False), body
    return str(body["id"])


async def _refused(env: Env, agent_id: str, code: str, **fields: Any) -> str:
    status, body = await _add(env, agent_id, fields.pop("name", "x"), **fields)
    assert body["error"]["code"] == code, body
    assert status == {"bad_request": 400, "too_large": 413, "rate_limited": 429}.get(
        code, 409
    )
    return str(body["error"]["message"])


def _inbox(env: Env) -> Inbox:
    assert env.machine.inbox is not None
    return env.machine.inbox


def _ids(items: list[dict[str, Any]]) -> list[str]:
    return [i["id"] for i in items]


async def _hits(env: Env, agent_id: str) -> list[dict[str, Any]]:
    """The hit limits that the operator sees."""
    found = await _get(env, agent_id)
    return [p for p in found["problems"] if p["code"] == "inbox_limit"]


# ----------------------------------------------------------------- reads


async def test_a_read_gives_only_the_items_of_its_inbox(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    # No call made these inboxes before.
    first = await _added(env, agent.id, "one", inbox="sensors")
    plain = await _added(env, agent.id, "two")
    second = await _added(env, agent.id, "three", inbox="sensors")
    assert await env.read(agent.id, inbox="never-used") == []
    status, body = await env.call(agent.id, "GET", "/inbox?inbox=sensors&limit=1")
    assert (status, _ids(body["items"]), body["queued"]) == (200, [first], 1)
    assert body["items"][0]["inbox"] == "sensors"
    (item,) = await env.read(agent.id)
    assert (item["id"], item["inbox"]) == (plain, "default")
    assert _ids(await env.read(agent.id, inbox="sensors")) == [second]
    assert await env.read(agent.id, inbox="default") == []


async def test_leases_retries_and_expiry_work_in_each_inbox(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    inbox = _inbox(env)
    ident = await _added(env, agent.id, "x", inbox="sensors")
    for attempt in range(1, 6):
        (item,) = await env.read(agent.id, inbox="sensors", lease=30)
        assert (item["id"], item["attempt"]) == (ident, attempt)
        assert await env.read(agent.id, inbox="sensors") == []
        env.clock.shift += timedelta(seconds=31)
    assert await env.read(agent.id, inbox="sensors") == []
    assert (await env.call(agent.id, "GET", f"/inbox/{ident}"))[1]["state"] == "failed"
    # A deadline, a renewal, and an ack of items of two inboxes in one call.
    end = env.clock() + timedelta(minutes=1)
    await inbox.put(agent.id, "peer", "peer", "P", {}, deadline=end, inbox="sensors")
    one = await _added(env, agent.id, "x", inbox="sensors")
    two = await _added(env, agent.id, "y")
    env.clock.shift += timedelta(minutes=2)
    await inbox.sweep()
    assert _ids(await env.read(agent.id, inbox="sensors")) == [one]
    assert _ids(await env.read(agent.id)) == [two]
    path = f"/inbox/{one}/lease"
    assert (await env.call(agent.id, "POST", path, {"seconds": 60}))[0] == 200
    assert (await env.ack(agent.id, one, two))["acked"] == [one, two]


# ------------------------------------------------------- keys and merges


async def test_a_repeated_key_gives_the_first_item_in_each_state(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    ident = await _added(env, agent.id, "x", inbox="sensors", key="k")

    async def again() -> None:
        status, body = await _add(env, agent.id, "x", inbox="sensors", key="k")
        assert (status, body) == (
            200,
            {"id": ident, "inbox": "sensors", "created": False, "merged": False},
        )

    await again()
    # The inbox is full, then the agent is at its rate.
    monkeypatch.setattr(inbox_rows, "MAX_WAITING_ITEMS", 1)
    await _refused(env, agent.id, "inbox_full", inbox="sensors", key="new")
    await again()
    monkeypatch.setattr(inbox_rows, "MAX_ADDS", 1)
    await _refused(env, agent.id, "rate_limited", inbox="sensors", key="new")
    await again()
    await env.read(agent.id, inbox="sensors")
    await again()
    await env.ack(agent.id, ident)
    await again()
    assert await env.read(agent.id, inbox="sensors") == []
    # The key belongs to one inbox.
    monkeypatch.undo()
    assert await _added(env, agent.id, "x", key="k") != ident


async def test_only_a_merge_joins_a_waiting_item(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    one = await _added(env, agent.id, "tank", text="1", data={"n": 1})
    two = await _added(env, agent.id, "tank", text="2")
    env.clock.shift += timedelta(minutes=1)
    status, body = await _add(env, agent.id, "tank", text="3", merge=True)
    assert (status, body["id"], body["merged"], body["created"]) == (
        200,
        two,
        True,
        False,
    )
    # Another name, another inbox and an item with a key take no merge.
    await _added(env, agent.id, "pump", merge=True)
    await _added(env, agent.id, "tank", merge=True, inbox="sensors")
    keyed = await _added(env, agent.id, "door", text="open", key="k")
    assert await _added(env, agent.id, "door", text="shut", merge=True) != keyed
    items = {i["id"]: i["data"] for i in await env.read(agent.id)}
    assert (items[one]["text"], items[one]["count"]) == ("1", 1)
    assert (items[two]["text"], items[two]["count"]) == ("3", 2)
    assert items[two]["first_at"] < items[two]["last_at"]
    assert items[keyed]["text"] == "open"
    # A leased item takes no merge.
    await _added(env, agent.id, "tank", merge=True)


# ---------------------------------------------------------------- limits


async def test_a_full_inbox_does_not_block_another_one(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent = await _agent(env)
    monkeypatch.setattr(inbox_rows, "MAX_WAITING_ITEMS", 2)
    for _ in range(2):
        await _added(env, agent.id, "x", inbox="sensors")
    text = await _refused(env, agent.id, "inbox_full", inbox="sensors")
    assert "sensors" in text
    # A merge needs no new place.
    assert (await _add(env, agent.id, "x", inbox="sensors", merge=True))[0] == 200
    await _added(env, agent.id, "x")
    # The operator sees it. The machine knows it, so it is no silent drop.
    (problem,) = await _hits(env, agent.id)
    assert "sensors" in problem["message"]
    assert problem["since"] is not None
    _, body = await env.call(agent.id, "GET", "/inbox?inbox=sensors&limit=1")
    assert body["dropped"] == 0
    env.clock.shift += timedelta(hours=25)
    assert await _hits(env, agent.id) == []


async def test_the_agent_has_a_limit_over_all_its_inboxes(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent, other = await _agent(env), await env.machine_agent()
    monkeypatch.setattr(inbox_rows, "MAX_WAITING_EVENTS", 2)
    ident = await _added(env, agent.id, "x", inbox="a")
    await _added(env, agent.id, "x", inbox="b")
    # A loop over names writes one record for the operator.
    for name in ("c", "d", "e"):
        await _refused(env, agent.id, "inbox_full", inbox=name)
    assert len(await _hits(env, agent.id)) == 1
    rows = await env.db("SELECT reason FROM machine_inbox_drops")
    assert [r["reason"] for r in rows] == ["events_full"]
    await _added(env, other.id, "x", inbox="c")
    # An ack makes room.
    await env.read(agent.id, inbox="a")
    await env.ack(agent.id, ident)
    await _added(env, agent.id, "x", inbox="c")


# --------------------------------------------- restart, agents, operator


async def test_an_agent_cannot_reach_the_inbox_of_another_agent(
    chat_env: Env,
) -> None:
    env = chat_env
    mine, other = await env.machine_agent(), await env.machine_agent()
    ident = await _added(env, mine.id, "x", inbox="sensors", key="k")
    assert await env.read(other.id, inbox="sensors") == []
    # The same name and key are another inbox and another item.
    theirs = await _added(env, other.id, "x", inbox="sensors", key="k")
    assert theirs != ident
    # No field names an agent.
    body = {"name": "x", "agent_id": mine.id}
    assert (await env.call(other.id, "POST", "/inbox/items", body))[0] == 400
    assert _ids(await env.read(mine.id, inbox="sensors")) == [ident]
    assert (await env.ack(other.id, ident))["not_found"] == [ident]


async def test_the_inbox_list_counts_only_the_own_items(chat_env: Env) -> None:
    env = chat_env
    mine, other = await env.machine_agent(), await env.machine_agent()
    await _added(env, mine.id, "x", inbox="sensors")
    await _added(env, mine.id, "y", inbox="sensors")
    await _added(env, other.id, "x", inbox="theirs")
    await env.read(mine.id, inbox="sensors", limit=1, lease=30)

    async def listed() -> list[tuple[str, int, int]]:
        status, body = await env.call(mine.id, "GET", "/inboxes")
        assert status == 200, body
        return [(i["name"], i["waiting"], i["held"]) for i in body["inboxes"]]

    assert await listed() == [("default", 0, 0), ("sensors", 1, 1)]
    # An item whose hold ended waits again. The list took no item.
    later = _inbox(env).now() + timedelta(seconds=31)
    _inbox(env).now = lambda: later
    assert await listed() == [("default", 0, 0), ("sensors", 2, 0)]
    # An inbox stays for 30 days after the end of its last item.
    items = await env.read(mine.id, inbox="sensors")
    assert [i["attempt"] for i in items] == [2, 1]
    await env.ack(mine.id, *_ids(items))
    assert await listed() == [("default", 0, 0), ("sensors", 0, 0)]
    gone = later + timedelta(days=31)
    _inbox(env).now = lambda: gone
    assert await listed() == [("default", 0, 0)]


# ------------------------------------------------------------- migration


def test_the_migration_moves_each_item_to_default(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, VERSION))
    now = "2026-12-10T00:00:00.000000+00:00"
    for state in ("queued", "acked"):
        conn.execute(
            "INSERT INTO machine_inbox (agent_id, kind, cause, cause_text, state,"
            " trace_id, span_id, data, created_at, updated_at)"
            " VALUES ('a', 'wake', 'app', 'x', ?, 't', 's', ?, ?, ?)",
            (state, json.dumps({"n": state}), now, now),
        )
    conn.execute("INSERT INTO machine_inbox_drops VALUES ('a', 'peer', ?)", (now,))
    conn.commit()
    assert VERSION in migrate(conn, default_source())
    rows = conn.execute("SELECT inbox, item_key, state, data FROM machine_inbox")
    assert [tuple(r) for r in rows] == [
        ("default", None, "queued", '{"n": "queued"}'),
        ("default", None, "acked", '{"n": "acked"}'),
    ]
    drops = conn.execute("SELECT inbox, reason FROM machine_inbox_drops")
    assert [tuple(r) for r in drops] == [("default", None)]
    # The reads that run often use the indexes. Each span and each app record
    # runs the first one.
    for sql, index in (
        (
            "SELECT id FROM machine_inbox WHERE agent_id = 'a' AND trace_id = 't'",
            "machine_inbox_trace",
        ),
        (
            "SELECT id FROM machine_inbox WHERE agent_id = 'a' AND inbox = 'b'"
            " AND item_key = 'k'",
            "machine_inbox_key",
        ),
        (
            "SELECT COUNT(*) FROM machine_inbox WHERE agent_id = 'a'"
            " AND inbox = 'b' AND state IN ('queued', 'leased')",
            # TASK-266.3 added this smaller index of the waiting items.
            "machine_inbox_waiting",
        ),
    ):
        plan = " ".join(r[3] for r in conn.execute(f"EXPLAIN QUERY PLAN {sql}"))
        assert index in plan
    conn.close()
