"""TASK-292.24: the most unanswered items of an agent, and what happens to one
more (design section 9.6). The router and the machine harness are the real ones."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any

import pytest
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.agents.definition import Concurrency
from hagent_app.router import (
    InvocationHandle,
    InvocationRequest,
    InvocationResult,
    store,
)
from hagent_app.storage.migrate import default_source
from helpers.agents import definition
from helpers.wait import wait_until

# These names are fixtures.
from test_machine_chat import Env, _chat
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_inbox_routing import _event, _until, _waits

# The migrations of the order numbers and of the callers that wait.
ARRIVAL, CALLERS = 20261230181026, 20261230190925


def _invoke(agent: Agent, text: str = "x") -> InvocationRequest:
    return InvocationRequest(agent.id, "invoke", text=text)


async def _end(handle: InvocationHandle) -> InvocationResult:
    return await asyncio.wait_for(handle.result(), 30)


# -------------------------------------------------- the rule refuse


async def test_the_limit_counts_the_items_with_no_answer(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent(concurrency={"max_unanswered": 2})
    held = [await env.submit(_invoke(agent)) for _ in range(2)]
    refused = await _end(await env.submit(_invoke(agent)))
    assert (refused.status, refused.error_code) == ("error", "queue_full")
    await _waits(env, agent.id, "default", 2)
    # Also when the agent has the item. The answer gives the place back.
    (item, _) = await env.read(agent.id, limit=100)
    refused = await _end(await env.submit(_invoke(agent)))
    assert refused.error_code == "queue_full"
    path = f"/inbox/{item['id']}/result"
    await env.call(agent.id, "POST", path, {"result": "done"})
    assert (await _end(held[0])).status == "ok"
    await env.submit(_invoke(agent))
    await _waits(env, agent.id, "default", 1)


async def test_a_trigger_that_merges_needs_no_place(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent(concurrency={"max_unanswered": 1})
    first = await env.submit(_event(agent.id))
    await first.taken()
    assert (await _end(await env.submit(_event(agent.id)))).status == "ok"
    refused = await _end(await env.submit(_event(agent.id, "t2")))
    assert refused.error_code == "queue_full"
    (item,) = await env.read(agent.id)
    assert item["data"]["count"] == 2
    # The agent has the item now, so one more is an item of its own.
    refused = await _end(await env.submit(_event(agent.id)))
    assert refused.error_code == "queue_full"


async def test_a_burst_of_one_trigger_needs_one_place(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent(concurrency={"max_unanswered": 1})
    handles = [await env.submit(_event(agent.id)) for _ in range(5)]
    await _waits(env, agent.id, "default", 1)
    assert not handles[0].done()
    for handle in handles[1:]:
        assert (await _end(handle)).status in {"ok", "coalesced"}


# ---------------------------------------------- the rule replace_oldest


async def test_one_more_item_replaces_the_oldest(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent(
        concurrency={"max_unanswered": 2, "when_full": "replace_oldest"}
    )
    handles = [await env.submit(_invoke(agent, f"m{n}")) for n in range(4)]
    for handle in handles[:2]:
        assert (await _end(handle)).status == "cancelled"
    await _waits(env, agent.id, "default", 2)
    items = await env.read(agent.id, limit=100)
    assert [i["data"]["text"] for i in items] == ["m2", "m3"]


@pytest.mark.parametrize("source", ["peer", "outside"])
async def test_nothing_replaces_a_message(chat_env: Env, source: str) -> None:
    """A message of an agent or a program has no place among the items that a
    newer one replaces, and it replaces none of them. ``test_rooms.py`` has the
    mention in a room."""
    env = chat_env
    peer = await env.machine_agent(name="Peer")
    agent = await env.machine_agent(
        concurrency={"max_unanswered": 1, "when_full": "replace_oldest"},
        peers={"accept_from": [peer.id]},
    )
    data = {**peer.definition.to_data(), "peers": {"send_to": [agent.id]}}
    await env.h.agents.update(peer.id, AgentDefinition.from_json(json.dumps(data)))
    call = await env.submit(_invoke(agent, "call"))
    caller = {"peer": {"agent_id": peer.id, "agent_name": "Peer"}}
    message = InvocationRequest(
        agent.id, source, text="m", caller=caller if source == "peer" else {}
    )
    messages = [await env.submit(message) for _ in range(2)]
    await _waits(env, agent.id, "default", 3)
    newer = await env.submit(_invoke(agent, "newer"))
    assert (await _end(call)).status == "cancelled"
    await _waits(env, agent.id, "default", 3)
    assert not any(h.done() for h in (*messages, newer))


async def test_the_chat_does_not_follow_the_limit(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent(
        concurrency={"max_unanswered": 1, "when_full": "replace_oldest"}
    )
    chats = [await env.submit(_chat(agent.id, f"m{n}")) for n in range(3)]
    call = await env.submit(_invoke(agent))
    await _waits(env, agent.id, "default", 4)
    assert not any(h.done() for h in (*chats, call))


@pytest.mark.parametrize("size", [4, 10])
async def test_a_place_that_is_free_replaces_nothing(chat_env: Env, size: int) -> None:
    env = chat_env
    agent = await env.machine_agent(
        concurrency={"max_unanswered": size, "when_full": "replace_oldest"}
    )
    handles = []
    for n in range(size):
        handles.append(await env.submit(_invoke(agent, f"m{n}")))
        await _waits(env, agent.id, "default", n + 1)
    assert not any(h.done() for h in handles)
    for n in range(2):
        await env.submit(_invoke(agent, "more"))
        assert (await _end(handles[n])).status == "cancelled"
        await _waits(env, agent.id, "default", size)
    assert not any(h.done() for h in handles[2:])


# ---------------------------------------- a fire that goes into the inbox


class _Gate:
    """Hold each ``Inbox`` call of ``name`` until ``go`` is set."""

    def __init__(self, env: Env, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
        self.at, self.go = asyncio.Event(), asyncio.Event()
        real = getattr(env.machine.inbox, name)

        async def held(*args: Any, **kwargs: Any) -> Any:
            self.at.set()
            await self.go.wait()
            return await real(*args, **kwargs)

        monkeypatch.setattr(env.machine.inbox, name, held)


async def test_a_fire_that_merges_later_holds_no_place(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two items fill the inbox, and a second fire of the trigger is on its way
    into the item of the first one. One more call replaces only the oldest."""
    env = chat_env
    agent = await env.machine_agent(
        concurrency={"max_unanswered": 2, "when_full": "replace_oldest"}
    )
    call = await env.submit(_invoke(agent, "a"))
    await call.taken()
    fire = await env.submit(_event(agent.id))
    await fire.taken()
    gate = _Gate(env, monkeypatch, "merge")
    fires = asyncio.create_task(env.submit(_event(agent.id)))
    await asyncio.wait_for(gate.at.wait(), 30)
    calls = asyncio.create_task(env.submit(_invoke(agent, "b")))
    gate.go.set()
    again, newer = await fires, await calls
    assert (await _end(call)).status == "cancelled"
    assert (await _end(again)).status == "ok"
    await newer.taken()
    await _waits(env, agent.id, "default", 2)
    assert not fire.done()
    assert not newer.done()
    items = await env.read(agent.id, limit=100)
    assert [i["data"].get("count") for i in items] == [2, None]


@pytest.mark.parametrize("rule", ["refuse", "replace_oldest"])
async def test_a_fire_whose_target_is_gone_needs_a_place(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch, rule: str
) -> None:
    """The agent gets the first fire while the second one is on its way."""
    env = chat_env
    agent = await env.machine_agent(
        concurrency={"max_unanswered": 1, "when_full": rule}
    )
    first = await env.submit(_event(agent.id))
    await first.taken()
    gate = _Gate(env, monkeypatch, "merge")
    fires = asyncio.create_task(env.submit(_event(agent.id)))
    await asyncio.wait_for(gate.at.wait(), 30)
    assert len(await env.read(agent.id)) == 1
    gate.go.set()
    second = await fires
    if rule == "refuse":
        result = await _end(second)
        assert (result.status, result.error_code) == ("error", "queue_full")
        assert not first.done()
        await _waits(env, agent.id, "default", 0)
    else:
        assert (await _end(first)).status == "cancelled"
        await second.taken()
        await _waits(env, agent.id, "default", 1)
        assert not second.done()


# ------------------------------------------------- the order of arrival
# ``test_router_order.py`` has random sequences.


def _fire(agent: Agent, state: str) -> InvocationRequest:
    request = _event(agent.id)
    request.data["changes"][0]["new_state"]["state"] = state
    return request


async def _states(env: Env, agent: Agent) -> list[str]:
    """The state in the data of each item that the agent reads, or its text."""
    items = await env.read(agent.id, limit=100)
    return [
        i["data"]["text"]
        if "text" in i["data"]
        else i["data"]["data"]["changes"][-1]["new_state"]["state"]
        for i in items
    ]


@pytest.mark.parametrize("leased", [False, True])
async def test_a_repeated_fire_does_not_replace_a_newer_call(
    chat_env: Env, leased: bool
) -> None:
    env = chat_env
    agent = await env.machine_agent(concurrency={"mode": "restart"})
    ends: list[InvocationResult] = []
    env.router.add_result_listener(ends.append)
    first = await env.submit(_event(agent.id))
    await first.taken()
    if leased:
        assert len(await env.read(agent.id)) == 1
    again = await env.submit(_event(agent.id))
    call = await env.submit(_invoke(agent, "newer"))
    await call.taken()
    assert (await _end(first)).status == "cancelled"
    # It merged into the first item, or it had a place of its own.
    assert (await _end(again)).status == ("cancelled" if leased else "ok")
    assert await _states(env, agent) == ["newer"]
    assert not call.done()
    told = [e.invocation_id for e in ends]
    assert sorted(told) == sorted([first.invocation_id, again.invocation_id])


async def test_a_restart_keeps_the_limit_and_the_order(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A message holds the lane while a repeated fire and a newer call arrive, and
    then the app stops."""
    env = chat_env
    agent = await env.machine_agent(concurrency={"mode": "restart"})
    first = await env.submit(_event(agent.id))
    await first.taken()
    gate = _Gate(env, monkeypatch, "put")
    message = InvocationRequest(agent.id, "outside", text="message")
    await env.submit(message)
    await asyncio.wait_for(gate.at.wait(), 30)
    await env.submit(_event(agent.id))
    await env.submit(_invoke(agent, "newer"))
    assert (await _end(first)).status == "cancelled"
    await env.router.stop()
    gate.go.set()
    await env.router.start(env.ctx)
    await _waits(env, agent.id, "default", 2)
    rows = await env.db("SELECT source FROM invocations WHERE status = 'running'")
    assert sorted(r["source"] for r in rows) == ["invoke", "outside"]
    texts = await _states(env, agent)
    assert texts[1] == "newer"
    assert "message" in texts[0]


async def test_the_items_count_after_a_restart(chat_env: Env) -> None:
    """The items stay in the inbox while the app is stopped. Their invocations go
    on after the start, so they keep their places and get their results."""
    env = chat_env
    agent = await env.machine_agent(
        concurrency={"max_unanswered": 2, "when_full": "replace_oldest"}
    )
    fire = await env.submit(_event(agent.id))
    await fire.taken()
    call = await env.submit(_invoke(agent, "a"))
    await call.taken()
    # The trigger is the newest one now.
    assert (await _end(await env.submit(_event(agent.id)))).status == "ok"
    await env.router.stop()
    assert (await _end(call)).error_code == "not_running"
    await env.router.start(env.ctx)
    newer = await env.submit(_invoke(agent, "b"))
    await newer.taken()
    await _waits(env, agent.id, "default", 2)
    (event, item) = await env.read(agent.id, limit=100)
    assert (event["kind"], item["data"]["text"]) == ("trigger", "b")
    path = f"/inbox/{item['id']}/result"
    await env.call(agent.id, "POST", path, {"result": "done"})
    assert (await _end(newer)).result == "done"
    await env.ack(agent.id, event["id"])
    await wait_until(lambda: not env.router._lanes)
    rows = await env.db("SELECT id, status FROM invocations")
    states = {r["id"]: r["status"] for r in rows}
    assert states[fire.invocation_id] == "ok"
    assert states[call.invocation_id] == "cancelled"


async def test_a_stop_while_merged_fires_go_in_gives_one_item(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent = await env.machine_agent(concurrency={"max_unanswered": 2})
    inbox = env.machine.inbox
    assert inbox is not None
    put = inbox.put
    doors = {"message": asyncio.Event(), "trigger": asyncio.Event()}
    seen: list[str] = []

    async def held(agent_id: str, kind: str, *args: Any, **kwargs: Any) -> Any:
        seen.append(kind)
        await doors[kind].wait()
        return await put(agent_id, kind, *args, **kwargs)

    monkeypatch.setattr(inbox, "put", held)
    # The message holds the lane, so the second fire merges into the first one.
    await env.submit(InvocationRequest(agent.id, "outside", text="m"))
    await wait_until(lambda: seen == ["message"])
    for state in ("1", "2"):
        await env.submit(_fire(agent, state))
    doors["message"].set()
    await wait_until(lambda: seen == ["message", "trigger"])
    await env.router.stop()
    doors["trigger"].set()
    await env.router.start(env.ctx)
    await _waits(env, agent.id, "default", 2)
    trigger = (await env.read(agent.id, limit=100))[1]
    changes = trigger["data"]["data"]["changes"]
    assert [c["new_state"]["state"] for c in changes] == ["1", "2"]
    await env.ack(agent.id, trigger["id"])

    async def ended() -> bool:
        rows = await env.db("SELECT status FROM invocations WHERE source = 'event'")
        return sorted(r["status"] for r in rows) == ["coalesced", "ok"]

    await _until(ended)


async def test_a_fire_does_not_merge_into_a_cancelled_item(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent = await env.machine_agent(concurrency={"mode": "restart"})
    first = await env.submit(_fire(agent, "1"))
    await first.taken()
    gate = _Gate(env, monkeypatch, "cancel")
    call = await env.submit(_invoke(agent))
    await asyncio.wait_for(gate.at.wait(), 30)
    last = await env.submit(_fire(agent, "2"))
    gate.go.set()
    assert (await _end(first)).status == "cancelled"
    assert (await _end(call)).status == "cancelled"
    await last.taken()
    await _waits(env, agent.id, "default", 1)
    assert await _states(env, agent) == ["2"]


async def test_the_newest_fire_gives_the_data(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Many fires arrive while the first one goes into the inbox."""
    env = chat_env
    agent = await env.machine_agent(concurrency={"mode": "single"})
    gate = _Gate(env, monkeypatch, "put")
    fires = [asyncio.create_task(env.submit(_fire(agent, str(n)))) for n in range(1, 8)]
    await asyncio.wait_for(gate.at.wait(), 30)
    gate.go.set()
    await asyncio.gather(*fires)
    (item,) = await env.read(agent.id, limit=100)
    assert item["data"]["count"] == 7
    assert item["data"]["data"]["changes"][-1]["new_state"]["state"] == "7"


# ------------------------------------------- a call whose caller waits


async def _state(env: Env, invocation_id: str) -> tuple[str, list[str]]:
    """The status of an invocation, and the states of its items."""
    (row,) = await env.db("SELECT status FROM invocations WHERE id = ?", invocation_id)
    items = await env.db(
        "SELECT state FROM machine_inbox WHERE invocation_id = ?", invocation_id
    )
    return row["status"], [i["state"] for i in items]


@pytest.mark.parametrize("leased", [False, True])
async def test_a_stop_ends_a_call_whose_caller_waits(
    chat_env: Env, leased: bool
) -> None:
    """The caller gets its result at the stop, so the agent must not get the call
    after it, also before the router starts again."""
    env = chat_env
    agent = await env.machine_agent(on_failure={"mode": "fixed", "value": "safe"})
    call = await env.router.submit(_invoke(agent), waits=True)
    await call.taken()
    if leased:
        assert len(await env.read(agent.id)) == 1
    await env.router.stop()
    result = await _end(call)
    assert (result.fallback_reason, result.result) == ("app_stopped", "safe")
    assert await env.read(agent.id, limit=100) == []
    env.clock.shift = timedelta(hours=1)
    assert await env.read(agent.id, limit=100) == []
    await env.router.start(env.ctx)
    assert await _state(env, call.invocation_id) == ("fallback", ["expired"])
    assert not env.router._lanes


async def test_a_start_ends_the_waiting_calls_of_a_crash(chat_env: Env) -> None:
    """After a crash, the row still runs and its item still waits. The machine
    starts before the router, so it already ends the item."""
    env = chat_env
    agent = await env.machine_agent()
    calls = [await env.router.submit(_invoke(agent, str(n))) for n in range(3)]
    for call in calls:
        await call.taken()
    assert len(await env.read(agent.id, limit=1)) == 1
    await env.router.stop()
    lost = [c.invocation_id for c in calls[:2]]
    await env.db(
        "UPDATE invocations SET caller_waits = 1 WHERE id IN (?, ?) RETURNING id", *lost
    )
    ends: list[InvocationResult] = []
    env.router.add_result_listener(ends.append)
    await env.machine.stop()
    await env.machine.start(env.ctx)
    for invocation_id in lost:
        assert await _state(env, invocation_id) == ("running", ["expired"])
    await env.router.start(env.ctx)
    for invocation_id in lost:
        status, items = await _state(env, invocation_id)
        assert (status in {"fallback", "error"}, items) == (True, ["expired"])
    assert [e.invocation_id for e in ends] == lost
    assert {e.fallback_reason for e in ends} == {"app_restart"}
    # Nobody waits for the third one, so it goes on.
    assert await _state(env, calls[2].invocation_id) == ("running", ["queued"])


async def test_a_start_ends_a_waiting_call_that_never_went_in(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    gate = _Gate(env, monkeypatch, "put")
    await env.submit(InvocationRequest(agent.id, "outside", text="m"))
    await asyncio.wait_for(gate.at.wait(), 30)
    call = await env.router.submit(_invoke(agent), waits=True)
    await env.router.stop()
    assert (await _end(call)).error_code == "not_running"
    gate.go.set()
    await env.router.start(env.ctx)
    await _waits(env, agent.id, "default", 1)
    status, items = await _state(env, call.invocation_id)
    assert (status, items) == ("error", [])
    (item,) = await env.read(agent.id, limit=100)
    assert item["kind"] == "message"


async def test_a_call_goes_on_when_its_caller_waits_no_more(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    call = await env.router.submit(_invoke(agent), waits=True)
    await call.taken()
    await env.router.detach(call.invocation_id)
    await env.router.stop()
    await env.router.start(env.ctx)
    (item,) = await env.read(agent.id, wait=25)
    path = f"/inbox/{item['id']}/result"
    await env.call(agent.id, "POST", path, {"result": "done"})
    await wait_until(lambda: not env.router._lanes)
    assert await _state(env, call.invocation_id) == ("ok", ["acked"])


@pytest.mark.parametrize("late", [False, True])
async def test_a_restart_gives_no_new_deadline(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch, late: bool
) -> None:
    """The app stops before the item of a background call is in the inbox."""
    env = chat_env
    agent = await env.machine_agent()
    env.router.harnesses.get("machine").now = env.clock  # type: ignore[attr-defined]
    gate = _Gate(env, monkeypatch, "put")
    begin = env.clock()
    call = await env.submit(_invoke(agent))
    await asyncio.wait_for(gate.at.wait(), 30)
    await env.router.stop()
    gate.go.set()
    env.clock.shift = timedelta(days=1) if late else timedelta(seconds=40)
    await env.router.start(env.ctx)
    if late:
        await wait_until(lambda: not env.router._lanes)
        status, items = await _state(env, call.invocation_id)
        assert (status, items) == ("error", [])
        assert await env.read(agent.id, limit=100) == []
    else:
        await _waits(env, agent.id, "default", 1)
        (row,) = await env.db("SELECT deadline FROM machine_inbox")
        left = datetime.fromisoformat(row["deadline"]) - begin
        assert timedelta(seconds=59) < left < timedelta(seconds=70)


# --------------------------------------------- the upgrade of a merged fire


async def test_an_upgrade_gives_a_merged_fire_one_time(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a database from before the order numbers, the head has the data of its
    part, but not its number. A later fire of the trigger is an item of its own."""
    env = chat_env
    agent = await env.machine_agent()
    gate = _Gate(env, monkeypatch, "put")
    await env.submit(InvocationRequest(agent.id, "outside", text="m"))
    await asyncio.wait_for(gate.at.wait(), 30)
    fires = [await env.submit(_fire(agent, state)) for state in "123"]
    gate.go.set()
    await _waits(env, agent.id, "default", 2)
    (_, trigger) = await env.read(agent.id, limit=100)
    await env.router.stop()

    texts = [
        f.read_text()
        for f in sorted(default_source().iterdir(), key=lambda f: f.name)
        if f.name.startswith((str(ARRIVAL), str(CALLERS)))
    ]
    assert len(texts) == 2

    def old(conn: sqlite3.Connection) -> None:
        # A fire that waited for its turn at the stop.
        store.insert(conn, "f" * 32, _fire(agent, "4"), status="queued")
        for text in texts:
            for column in re.findall(r"ADD COLUMN (\w+)", text):
                conn.execute(f"ALTER TABLE invocations DROP COLUMN {column}")
        for text in texts:
            conn.executescript(text)

    await env.h.db.run(old)
    await env.router.start(env.ctx)
    later = "f" * 32

    async def placed() -> bool:
        return (await _state(env, later))[1] == ["queued"]

    await _until(placed)
    rows = await env.db("SELECT data FROM machine_inbox WHERE kind = 'trigger'")
    states = [
        [c["new_state"]["state"] for c in json.loads(r["data"])["data"]["changes"]]
        for r in rows
    ]
    assert states == [["1", "2", "3"], ["4"]]
    await env.ack(agent.id, trigger["id"])

    async def ended() -> bool:
        found = [(await _state(env, f.invocation_id))[0] for f in fires]
        return found == ["ok", "coalesced", "coalesced"]

    await _until(ended)
    assert await _state(env, later) == ("running", ["queued"])


# ------------------------------------------ the end of a replaced item


async def test_a_burst_ends_each_invocation_that_it_replaces(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent(concurrency={"mode": "restart"})
    ends: list[InvocationResult] = []
    env.router.add_result_listener(ends.append)
    first = await env.submit(_invoke(agent, "m0"))
    await first.taken()
    burst = [await env.submit(_invoke(agent, f"m{n}")) for n in range(1, 4)]
    replaced = [first, *burst[:2]]
    for handle in replaced:
        assert (await _end(handle)).status == "cancelled"
    assert [e.invocation_id for e in ends if e.status == "cancelled"] == [
        h.invocation_id for h in replaced
    ]
    await _waits(env, agent.id, "default", 1)
    assert not burst[2].done()


async def test_a_stop_during_a_cancel_records_the_cancel(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    handle = await env.submit(_invoke(agent))
    await handle.taken()
    assert env.machine.inbox is not None
    cancel = env.machine.inbox.cancel
    begun = asyncio.Event()

    async def slow(*args: Any) -> Any:
        begun.set()
        await asyncio.sleep(0.05)
        return await cancel(*args)

    monkeypatch.setattr(env.machine.inbox, "cancel", slow)
    assert await env.router.cancel(handle.invocation_id)
    await begun.wait()
    await env.router.stop()
    assert (await _end(handle)).status == "cancelled"
    rows = await env.db("SELECT status FROM invocations")
    assert [r["status"] for r in rows] == ["cancelled"]


async def test_a_stop_after_a_replacement_ends_the_merged_fires(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A merged fire whose head was replaced never runs, also when the app stops
    at once. Each invocation gives its result one time."""
    env = chat_env
    agent = await env.machine_agent(concurrency={"mode": "restart"})
    ends: list[InvocationResult] = []
    env.router.add_result_listener(ends.append)
    gate = _Gate(env, monkeypatch, "put")
    message = await env.submit(InvocationRequest(agent.id, "outside", text="m"))
    await asyncio.wait_for(gate.at.wait(), 30)
    fires = [await env.submit(_event(agent.id)) for _ in range(2)]
    await env.submit(_invoke(agent))
    await env.router.stop()
    del message
    for fire in fires:
        assert (await _end(fire)).status == "cancelled"
    rows = await env.db("SELECT id, status FROM invocations WHERE source = 'event'")
    assert {r["id"]: r["status"] for r in rows} == {
        f.invocation_id: "cancelled" for f in fires
    }
    told = [e.invocation_id for e in ends if e.source == "event"]
    assert sorted(told) == sorted(f.invocation_id for f in fires)
    part = next(e for e in ends if e.invocation_id == fires[1].invocation_id)
    assert part.coalesced_into == fires[0].invocation_id


async def test_a_cancel_of_an_invocation_that_ends_keeps_its_result(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    handle = await env.submit(_invoke(agent))
    settling, go = asyncio.Event(), asyncio.Event()
    settle = env.router._settle_parts

    async def slow(*args: Any) -> None:
        settling.set()
        await go.wait()
        await settle(*args)

    monkeypatch.setattr(env.router, "_settle_parts", slow)
    (item,) = await env.read(agent.id, wait=25)
    path = f"/inbox/{item['id']}/result"
    await env.call(agent.id, "POST", path, {"result": "done"})
    await settling.wait()
    assert not await env.router.cancel(handle.invocation_id)
    go.set()
    result = await _end(handle)
    assert (result.status, result.result) == ("ok", "done")


# ------------------------------------------------- the old definitions


@pytest.mark.parametrize(
    ("old", "limit", "rule"),
    [
        ({}, 10, "refuse"),
        ({"mode": "queued", "queue_size": 7}, 7, "refuse"),
        ({"queue_size": 7}, 7, "refuse"),
        ({"mode": "single", "queue_size": 7}, 1, "refuse"),
        ({"mode": "restart", "queue_size": 7}, 1, "replace_oldest"),
        (
            {
                "mode": "queued",
                "queue_size": 3,
                "coalesce": False,
                "coalesce_sources": ["event"],
                "coalesce_max_changes": 10,
            },
            3,
            "refuse",
        ),
    ],
)
def test_the_old_fields_map_to_the_limit(
    old: dict[str, Any], limit: int, rule: str
) -> None:
    data = definition(kind="machine", concurrency=old)
    for found in (
        AgentDefinition.from_json(json.dumps(data)),
        AgentDefinition.model_validate(data, strict=False),
    ):
        assert found.concurrency == Concurrency(max_unanswered=limit, when_full=rule)  # type: ignore[arg-type]
        assert found.to_data()["concurrency"] == {
            "max_unanswered": limit,
            "when_full": rule,
        }
