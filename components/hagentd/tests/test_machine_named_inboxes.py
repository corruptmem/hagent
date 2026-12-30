"""TASK-266.1: the named inboxes of a machine agent, and the items that a
program in the machine adds.

The tests use the real channel of the agent.
"""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
import json
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine.inbox import Inbox, InboxError
from hagent_app.machine.problems import UNREAD_AGE
from hagent_app.machine.trace_view import TurnFilter, list_turns
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.migrations import before
from helpers.wait import WAIT_SECONDS, wait_until

# These names are fixtures.
from test_machine_chat import Env, _chat, _items, _remove, _waiting
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_unread import _agent, _get, _put

VERSION = 20261224003600
LATER = UNREAD_AGE + timedelta(minutes=1)
RULE = "1 to 64 characters"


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


async def test_a_read_can_lease_only_items_of_one_kind(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    older = await _added(env, agent.id, "queued event")
    result = await _inbox(env).put(agent.id, "invocation", "invocation", "Invoke", {})
    assert result.item is not None
    status, body = await env.call(agent.id, "GET", "/inbox?kind=invocation&limit=1")
    assert (status, _ids(body["items"]), body["queued"]) == (200, [result.item.id], 1)
    (event,) = await env.read(agent.id)
    assert (event["id"], event["attempt"]) == (older, 1)
    for bad in ("", "No%20kind"):
        status, body = await env.call(agent.id, "GET", f"/inbox?kind={bad}")
        assert (status, body["error"]["code"]) == (400, "bad_request")


async def test_an_item_has_the_fields_of_the_add(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    ident = await _added(env, agent.id, " tank \n low ", text="8 %", data=[1, None])
    # The answer is a receipt: the item does not exist before its first lease.
    status, _body = await env.call(agent.id, "GET", f"/inbox/{ident}")
    assert status == 404
    (item,) = await env.read(agent.id)
    assert (item["kind"], item["cause"], item["cause_text"]) == (
        "event",
        "machine",
        "tank low",
    )
    data = item["data"]
    assert data["first_at"] == data["last_at"] == item["created_at"]
    assert {k: data[k] for k in ("name", "text", "data", "count")} == {
        "name": "tank low",
        "text": "8 %",
        "data": [1, None],
        "count": 1,
    }
    assert (await env.call(agent.id, "GET", f"/inbox/{ident}"))[0] == 200


@pytest.mark.parametrize("name", ["", "A", "-a", "a b", "a" * 65, "a/b", "ä", "a\n"])
async def test_a_bad_inbox_name_gets_the_rule(chat_env: Env, name: str) -> None:
    env = chat_env
    agent = await env.machine_agent()
    status, body = await env.call(
        agent.id, "GET", "/inbox", params={"inbox": name, "wait": "0"}
    )
    assert (status, body["error"]["code"]) == (400, "bad_request")
    assert RULE in body["error"]["message"]
    assert RULE in await _refused(env, agent.id, "bad_request", inbox=name)


async def test_a_bad_field_of_an_item_is_refused(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    bad: list[dict[str, Any]] = [
        {"name": ""},
        {"name": 3},
        {"name": "x" * 121},
        {"text": "x" * 8001},
        {"text": 3},
        {"key": ""},
        {"key": "x" * 201},
        {"merge": "yes"},
        {"merge": True, "key": "k"},
        {"inbox": 3},
        {"other": 1},
        {"text": "\ud800"},
        {"data": {"a": "\ud800"}},
    ]
    for fields in bad:
        await _refused(env, agent.id, "bad_request", **fields)
    await _refused(env, agent.id, "too_large", data="x" * (64 * 1024))
    assert await env.read(agent.id) == []
    await _added(env, agent.id, "a-_9" * 30, inbox="a" * 64, key="x" * 200)


async def test_two_readers_of_two_inboxes_wait_at_the_same_time(
    chat_env: Env,
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    polls = _inbox(env)._polls
    named = asyncio.create_task(env.read(agent.id, inbox="sensors", wait=60))
    plain = asyncio.create_task(env.read(agent.id, wait=60))
    await wait_until(lambda: len(polls) == 2)
    ident = await _added(env, agent.id, "x", inbox="sensors")
    async with asyncio.timeout(WAIT_SECONDS):
        assert _ids(await named) == [ident]
    assert not plain.done()
    other = await _added(env, agent.id, "y")
    async with asyncio.timeout(WAIT_SECONDS):
        assert _ids(await plain) == [other]
    # The last poll of an inbox takes its signal with it.
    await wait_until(lambda: not polls)
    assert _inbox(env)._signals == {}


async def test_open_polls_of_other_inboxes_leave_room_for_default(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hagent_app.machine.inbox.ALIVE_SECONDS", 0.05)
    env = chat_env
    agent, other = await env.machine_agent(), await env.machine_agent()
    monkeypatch.setattr(inbox_rows, "MAX_NAMED_POLLS", 6)
    polls = _inbox(env)._polls

    def poll(agent_id: str, name: str) -> asyncio.Task[list[dict[str, Any]]]:
        return asyncio.create_task(env.read(agent_id, inbox=name, wait=60))

    tasks = [poll(agent.id, "a") for _ in range(4)]
    await wait_until(lambda: sum(polls.values()) == 4)
    # The limit of one inbox, then the total of the inboxes with a name.
    status, body = await env.call(agent.id, "GET", "/inbox?inbox=a&wait=60")
    assert (status, body["error"]["code"]) == (429, "rate_limited")
    tasks += [poll(agent.id, "b"), poll(agent.id, "c")]
    await wait_until(lambda: sum(polls.values()) == 6)
    status, body = await env.call(agent.id, "GET", "/inbox?inbox=d&wait=60")
    assert (status, body["error"]["code"]) == (429, "rate_limited")
    # Another agent has its own total, and a read with no wait is no poll.
    tasks.append(poll(other.id, "d"))
    assert await env.read(agent.id, inbox="d") == []
    tasks += [poll(agent.id, "default") for _ in range(4)]
    await wait_until(lambda: sum(polls.values()) == 11)
    ident = await _added(env, agent.id, "x")
    done, _ = await asyncio.wait(
        tasks[-4:], timeout=WAIT_SECONDS, return_when=asyncio.FIRST_COMPLETED
    )
    assert [_ids(t.result()) for t in done] == [[ident]]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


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


async def test_adds_with_one_key_at_the_same_time_make_one_item(
    chat_env: Env,
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    found = await asyncio.gather(*(_add(env, agent.id, "x", key="k") for _ in range(8)))
    assert sorted(status for status, _ in found) == [200] * 7 + [201]
    assert len({body["id"] for _, body in found}) == 1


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


async def test_a_trigger_and_an_event_never_merge(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    inbox = _inbox(env)

    async def trigger(name: str) -> bool:
        body: dict[str, Any] = {"trigger": {}, "data": {}}
        put = await inbox.put(
            agent.id, "trigger", "event", "T", body, merge_key="tank", inbox=name
        )
        return put.merged

    assert not await trigger("default")
    await _added(env, agent.id, "tank", merge=True)
    assert not await trigger("sensors")
    assert await trigger("default")
    kinds = [i["kind"] for i in await env.read(agent.id)]
    assert kinds == ["trigger", "event"]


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


async def test_events_never_block_the_operator_or_the_app(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    monkeypatch.setattr(inbox_rows, "MAX_WAITING_ITEMS", 2)
    monkeypatch.setattr(inbox_rows, "MAX_WAITING_EVENTS", 2)
    monkeypatch.setattr(inbox_rows, "MAX_ADDS", 3)
    for _ in range(2):
        await _added(env, agent.id, "x")
    await _refused(env, agent.id, "inbox_full")
    await env.submit(_chat(agent.id, "hello"))
    await _waiting(env, agent.id, 3)
    put = await _inbox(env).put(agent.id, "trigger", "event", "T", {})
    assert put.item is not None
    # Their own limit still holds.
    put = await _inbox(env).put(agent.id, "peer", "peer", "P", {})
    assert put.item is None
    with pytest.raises(InboxError, match="limit"):
        await _inbox(env).put(agent.id, "wake", "app", "W", {})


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


async def test_a_loop_that_adds_gets_rate_limited(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent, other = await _agent(env), await env.machine_agent()
    monkeypatch.setattr(inbox_rows, "MAX_ADDS", 3)
    await _added(env, agent.id, "x", inbox="a")
    # A merge counts too, and a repeated key does not.
    assert (await _add(env, agent.id, "x", inbox="a", merge=True))[0] == 200
    await _added(env, agent.id, "x", key="k")
    assert (await _add(env, agent.id, "x", key="k"))[0] == 200
    for name in ("a", "b"):
        await _refused(env, agent.id, "rate_limited", inbox=name)
    assert len(await _hits(env, agent.id)) == 1
    assert len(await env.db("SELECT 1 FROM machine_inbox_drops")) == 1
    await _added(env, other.id, "x")
    # The window ends.
    monkeypatch.setattr(inbox_rows, "ADD_WINDOW_SECONDS", 0.0)
    await _added(env, agent.id, "x")


async def test_the_memory_of_the_names_has_a_limit(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    monkeypatch.setattr(inbox_rows, "MAX_KNOWN_INBOXES", 3)
    await env.read(agent.id)
    for n in range(6):
        await env.read(agent.id, inbox=f"i{n}")
    inbox = _inbox(env)
    assert list(inbox._read_at[agent.id]) == ["default", "i4", "i5"]
    assert inbox._signals == {}
    assert inbox.last_read(agent.id) is not None


# --------------------------------------------- restart, agents, operator


async def test_items_and_keys_stay_across_a_restart(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    ident = await _added(env, agent.id, "x", inbox="sensors", key="k")
    fresh = Inbox(env.h.db)
    event = inbox_rows.event_of({"name": "x", "inbox": "sensors", "key": "k"})
    receipt = await fresh.add_event(agent.id, event)
    assert (receipt.id, receipt.created) == (ident, False)
    none = await fresh.read(agent.id, wait=0, limit=10, lease=60)
    assert none.items == []
    found = await fresh.read(agent.id, wait=0, limit=10, lease=60, inbox="sensors")
    assert [i.id for i in found.items] == [ident]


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


async def test_the_operator_sees_and_removes_an_item_of_the_machine(
    chat_env: Env,
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    ident = await _added(env, agent.id, "x", inbox="sensors")
    (item,) = await _items(env, agent.id)
    assert (item["id"], item["inbox"], item["removable"]) == (ident, "sensors", True)
    assert (await _remove(env, agent.id, ident))[0] == 200
    assert await env.read(agent.id, inbox="sensors") == []
    seen = await _added(env, agent.id, "x", inbox="sensors")
    await env.read(agent.id, inbox="sensors")
    assert (await _remove(env, agent.id, seen))[0] == 409


async def test_the_chat_does_not_show_the_work_of_a_service(chat_env: Env) -> None:
    env = chat_env
    agent = await _agent(env)

    async def entries() -> list[dict[str, Any]]:
        response = await env.api.get(f"/api/agents/{agent.id}/machine/chat")
        found: list[dict[str, Any]] = (await response.json())["entries"]
        return found

    await _added(env, agent.id, "x", inbox="sensors")
    (item,) = await env.read(agent.id, inbox="sensors")
    await env.post(agent.id, {"text": "Low", "started_by": item["id"]})
    (entry,) = await entries()
    # The UI shows no work for a turn of another inbox (``entries.ts``).
    assert (entry["type"], entry["turn"]["inbox"]) == ("message", "sensors")
    assert await env.machine.sensor_status(agent) == "idle"

    await _added(env, agent.id, "y")
    (item,) = await env.read(agent.id)
    env.clock.shift += timedelta(hours=1)
    await env.post(agent.id, {"text": "Hi", "started_by": item["id"]})
    latest, earlier = await entries()
    assert latest["type"] == earlier["type"] == "message"
    assert latest["turn"]["cause_text"] == item["cause_text"]


async def test_an_item_of_a_service_is_a_turn_from_its_first_record(
    chat_env: Env,
) -> None:
    env = chat_env
    agent = await env.machine_agent()

    async def turns() -> list[tuple[str | None, str]]:
        found = await env.ctx.db.run(
            lambda c: list_turns(c, agent.id, TurnFilter(limit=10))
        )
        return [(t["item_id"], t["cause_text"]) for t in found["turns"]]

    one = await _added(env, agent.id, "by message", inbox="sensors")
    two = await _added(env, agent.id, "by span", inbox="sensors")
    await _added(env, agent.id, "quiet", inbox="sensors")
    plain = await _added(env, agent.id, "plain")
    first, second, _ = await env.read(agent.id, inbox="sensors")
    assert await turns() == [(plain, "plain")]
    head = {"traceparent": first["traceparent"]}
    status, _ = await env.call(
        agent.id, "POST", "/messages", {"text": "Low"}, headers=head
    )
    assert status == 201
    _, trace, parent, _ = second["traceparent"].split("-")
    span = {
        "traceId": trace,
        "spanId": "c" * 16,
        "parentSpanId": parent,
        "name": "work",
        "startTimeUnixNano": str(time.time_ns()),
        "endTimeUnixNano": str(time.time_ns()),
    }
    body = {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}
    assert (await env.call(agent.id, "POST", "/otel/v1/traces", body))[0] == 200
    assert await turns() == [(two, "by span"), (one, "by message"), (plain, "plain")]


async def _default_warns(env: Env, agent_id: str) -> bool:
    found = await _get(env, agent_id)
    return ("inbox_not_read", "default") in {
        (p["code"], p["inbox"]) for p in found["problems"]
    }


async def test_another_inbox_does_not_change_the_warning_of_default(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hagent_app.machine.inbox.ALIVE_SECONDS", 0.05)
    env = chat_env
    agent = await _agent(env)
    # An item that waits in another inbox gives no warning of ``default``.
    ident = await _added(env, agent.id, "x", inbox="sensors")
    env.clock.shift += LATER
    assert not await _default_warns(env, agent.id)
    assert (await _get(env, agent.id))["waiting"] == 0
    # The reads, the lease and the ack of a service do not hide it.
    await _put(env, agent.id)
    env.clock.shift += LATER
    await env.read(agent.id, inbox="sensors", lease=3600)
    assert await _default_warns(env, agent.id)
    await env.call(agent.id, "POST", f"/inbox/{ident}/lease", {"seconds": 3600})
    assert await _default_warns(env, agent.id)
    await env.ack(agent.id, ident)
    assert await _default_warns(env, agent.id)
    poll = asyncio.create_task(env.read(agent.id, inbox="sensors", wait=60))
    await wait_until(lambda: (agent.id, "sensors") in _inbox(env)._polls)
    assert await _default_warns(env, agent.id)
    poll.cancel()
    await asyncio.gather(poll, return_exceptions=True)
    await env.read(agent.id)
    assert not await _default_warns(env, agent.id)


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
