"""TASK-293.7: the operator sends a failed inbox item again (design-machine section
18.9). The router, the machine harness and the routes are the real ones."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.machine import inbox as inbox_rows
from hagent_app.router import InvocationRequest
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent
from helpers.migrations import before

# These names are fixtures.
from test_machine_chat import Env, _items, _message_with_file, _waiting
from test_machine_chat import env as chat_env  # noqa: F401

FIRE = {"changes": [{"entity_id": "sensor.a", "new_state": {"state": "1"}}]}


async def _resend(env: Env, agent_id: str, item_id: str) -> tuple[int, Any]:
    response = await env.api.post(
        f"/api/agents/{agent_id}/machine/inbox/{item_id}/resend"
    )
    return response.status, await response.json()


async def _fail(env: Env, agent_id: str, item_id: str) -> dict[str, Any]:
    """The agent leases the item 5 times and never acks it."""
    inbox = env.machine.inbox
    assert inbox is not None
    for _ in range(inbox_rows.MAX_ATTEMPTS):
        assert item_id in [i["id"] for i in await env.read(agent_id, limit=100)]
        env.clock.shift += timedelta(hours=1)
    await inbox.sweep()
    (item,) = [i for i in await _items(env, agent_id) if i["id"] == item_id]
    assert item["state"] == "failed"
    return item


async def test_the_operator_sends_a_failed_message_again(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    handle, item, ref = await _message_with_file(env, agent.id, "Check the hall.")
    assert (item["resendable"], item["resent_from"]) == (False, None)
    old = await _fail(env, agent.id, item["id"])
    assert (await handle.result()).error_code == "inbox_failed"
    assert old["resendable"]

    status, new = await _resend(env, agent.id, old["id"])
    assert status == 200
    same = ("kind", "cause", "cause_text", "inbox", "data")
    assert [new[k] for k in same] == [old[k] for k in same]
    assert (new["state"], new["attempt"], new["resent_from"]) == (
        "queued",
        0,
        old["id"],
    )
    assert new["id"] != old["id"]
    now = {i["id"]: i for i in await _items(env, agent.id)}
    assert now[old["id"]] == {**old, "resendable": False, "resent_as": new["id"]}

    # The agent gets the item and its file, but not the fields of the operator.
    (got,) = await env.read(agent.id)
    assert (got["id"], got["data"]) == (new["id"], old["data"])
    assert not {"resent_from", "resent_as", "resendable"} & set(got)
    path = f"/inbox/{new['id']}/files/{ref['id']}"
    assert (await env.call(agent.id, "GET", path))[0] == 200
    await env.ack(agent.id, new["id"])

    response = await env.api.get(f"/api/agents/{agent.id}/machine/chat")
    entries = (await response.json())["entries"]
    shown = [(e["id"], e["failed"], e["resendable"]) for e in entries]
    assert sorted(shown) == sorted(
        [(old["id"], True, False), (new["id"], False, False)]
    )


async def test_an_item_goes_again_one_time(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    await env.submit(InvocationRequest(agent.id, "outside", text="m"))
    (item,) = await _waiting(env, agent.id)
    assert (await _resend(env, agent.id, item["id"]))[1]["error"]["code"] == "conflict"
    await _fail(env, agent.id, item["id"])
    answers = await asyncio.gather(
        *(_resend(env, agent.id, item["id"]) for _ in range(3))
    )
    assert sorted(a[0] for a in answers) == [200, 409, 409]
    (new,) = await _waiting(env, agent.id)
    # The new item can fail and go again too.
    await _fail(env, agent.id, new["id"])
    status, third = await _resend(env, agent.id, new["id"])
    assert (status, third["resent_from"]) == (200, new["id"])


async def test_a_trigger_goes_again_to_its_inbox_and_does_not_merge(
    chat_env: Env,
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    fire = InvocationRequest(
        agent.id, "event", data=FIRE, caller={"trigger_id": "t"}, inbox="sensors"
    )
    await env.submit(fire)
    (item,) = await _waiting(env, agent.id)
    for _ in range(inbox_rows.MAX_ATTEMPTS):
        assert (await env.call(agent.id, "GET", "/inbox?inbox=sensors"))[0] == 200
        env.clock.shift += timedelta(hours=1)
    assert env.machine.inbox is not None
    await env.machine.inbox.sweep()
    status, new = await _resend(env, agent.id, item["id"])
    assert (status, new["inbox"], new["kind"]) == (200, "sensors", "trigger")
    assert new["data"] == item["data"]
    await env.submit(fire)
    waiting = await _waiting(env, agent.id, 2)
    assert [i["data"]["count"] for i in waiting] == [1, 1]


async def test_a_call_cannot_go_again(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    await env.submit(InvocationRequest(agent.id, "invoke", text="x"))
    (item,) = await _waiting(env, agent.id)
    # Also when it failed: its caller has its result.
    await env.db(
        "UPDATE machine_inbox SET state = 'failed', ended_at = created_at"
        " WHERE id = ? RETURNING id",
        int(item["id"].removeprefix("inbox-")),
    )
    status, body = await _resend(env, agent.id, item["id"])
    assert (status, body["error"]["code"]) == (409, "not_resendable")
    (only,) = await _items(env, agent.id)
    assert (only["state"], only["resendable"]) == ("failed", False)


async def test_a_refused_resend_changes_nothing(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent, other = await env.machine_agent(), await env.machine_agent(name="Other")
    await env.submit(
        InvocationRequest(agent.id, "event", data=FIRE, caller={"trigger_id": "t"})
    )
    (item,) = await _waiting(env, agent.id)
    old = await _fail(env, agent.id, item["id"])

    async def refused(agent_id: str) -> tuple[int, str]:
        status, body = await _resend(env, agent_id, old["id"])
        return status, body["error"]["code"]

    assert await refused(other.id) == (404, "not_found")
    with monkeypatch.context() as patch:
        patch.setattr(inbox_rows, "MAX_WAITING_ITEMS", 0)
        assert await refused(agent.id) == (409, "inbox_full")
    assert await env.db("SELECT 1 FROM machine_inbox_drops") == []
    await env.h.agents.set_enabled(agent.id, False)
    assert await refused(agent.id) == (409, "agent_off")
    assert await _items(env, agent.id) == [old]


async def test_a_resend_starts_the_machine(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    await env.submit(InvocationRequest(agent.id, "outside", text="m"))
    (item,) = await _waiting(env, agent.id)
    await _fail(env, agent.id, item["id"])
    started = asyncio.Event()

    async def ensure(agent_id: str, *_: Any) -> None:
        assert agent_id == agent.id
        started.set()

    monkeypatch.setattr(env.machine, "ensure", ensure)
    assert (await _resend(env, agent.id, item["id"]))[0] == 200
    await asyncio.wait_for(started.wait(), 30)


def test_the_migration_keeps_the_items(tmp_path: Path) -> None:
    (name,) = [
        f.name
        for f in default_source().iterdir()
        if f.name.endswith("_inbox_resend.sql")
    ]
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, int(name.split("_")[0])))
    agent = old_agent(
        conn,
        {
            "kind": "machine",
            "name": "Box",
            "instructions": "Keep the rooms warm.",
            "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
        },
    ).id
    conn.execute(
        "INSERT INTO machine_inbox (agent_id, kind, cause, cause_text, state,"
        " trace_id, span_id, data, created_at, updated_at) VALUES (?, 'message',"
        " 'operator', 'x', 'failed', 't', 's', '{}', 'c', 'u')",
        (agent,),
    )
    conn.commit()
    indexes = "SELECT name, sql FROM sqlite_master WHERE tbl_name = 'machine_inbox'"
    names = {r[0] for r in conn.execute(indexes)}
    (old,) = [dict(r) for r in conn.execute("SELECT * FROM machine_inbox")]
    migrate(conn)
    (new,) = [dict(r) for r in conn.execute("SELECT * FROM machine_inbox")]
    assert new == {**old, "resent_from": None, "resent_as": None}
    assert names <= {r[0] for r in conn.execute(indexes)}
