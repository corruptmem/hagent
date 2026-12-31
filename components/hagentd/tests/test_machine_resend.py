"""TASK-293.7: the operator sends a failed inbox item again (design-machine section
18.9). The router, the machine harness and the routes are the real ones."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
import json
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
from helpers.wait import wait_until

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
    await env.h.agents.set_enabled(agent.id, True)
    assert await _items(env, agent.id) == [old]


async def _failed_row(
    env: Env, agent_id: str, kind: str, cause: str, data: dict[str, Any]
) -> str:
    """A failed item of the kind in the database."""
    now = env.clock().isoformat()
    (row,) = await env.db(
        "INSERT INTO machine_inbox (agent_id, kind, cause, cause_text, state, attempt,"
        " trace_id, span_id, data, created_at, updated_at, ended_at) VALUES"
        " (?, ?, ?, 'x', 'failed', 5, ?, ?, ?, ?, ?, ?) RETURNING id",
        agent_id,
        kind,
        cause,
        "a" * 32,
        "b" * 16,
        json.dumps(data),
        now,
        now,
        now,
    )
    return f"inbox-{row['id']}"


async def test_room_news_cannot_go_again(chat_env: Env) -> None:
    """The next news of the room brings the same messages."""
    env = chat_env
    agent = await env.machine_agent()
    room = {"id": "room-" + "c" * 32, "name": "Home"}
    ident = await _failed_row(
        env,
        agent.id,
        "room_news",
        "room",
        {"room": room, "from": 1, "to": 2, "count": 2},
    )
    (item,) = await _items(env, agent.id)
    assert (item["state"], item["resendable"]) == ("failed", False)
    status, body = await _resend(env, agent.id, ident)
    assert (status, body["error"]["code"]) == (409, "not_resendable")
    assert "next news of the room" in body["error"]["message"]
    assert len(await _items(env, agent.id)) == 1


@pytest.mark.parametrize(
    ("kind", "cause", "limit", "code", "says"),
    [
        ("event", "machine", "MAX_WAITING_ITEMS", "inbox_full", "inbox default"),
        ("event", "machine", "MAX_WAITING_EVENTS", "inbox_full", "waiting events"),
        ("event", "machine", "MAX_ADDS", "rate_limited", "adds in"),
        ("trigger", "input", "MAX_WAITING_INPUTS", "inbox_full", "changes of inputs"),
        ("trigger", "event", "MAX_WAITING_ITEMS", "inbox_full", "inbox default"),
        ("message", "operator", "MAX_WAITING_ITEMS", "inbox_full", "inbox default"),
    ],
)
async def test_a_resend_passes_the_limit_of_its_kind(  # noqa: PLR0913, PLR0917
    chat_env: Env,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    cause: str,
    limit: str,
    code: str,
    says: str,
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    data = {"name": "n", "text": "t", "data": None}
    idents = [await _failed_row(env, agent.id, kind, cause, data) for _ in range(3)]
    monkeypatch.setattr(inbox_rows, limit, 2)
    for ident in idents[:2]:
        assert (await _resend(env, agent.id, ident))[0] == 200
    before = await _items(env, agent.id)
    status, body = await _resend(env, agent.id, idents[2])
    assert (status, body["error"]["code"]) == (409, code)
    assert says in body["error"]["message"]
    assert "2" in body["error"]["message"]
    # The operator can try again later.
    assert await _items(env, agent.id) == before
    assert [i["resendable"] for i in before if i["id"] == idents[2]] == [True]
    monkeypatch.setattr(inbox_rows, limit, 3)
    assert (await _resend(env, agent.id, idents[2]))[0] == 200


async def test_the_change_of_an_input_does_not_meet_the_other_limit(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    ident = await _failed_row(env, agent.id, "trigger", "input", {})
    monkeypatch.setattr(inbox_rows, "MAX_WAITING_ITEMS", 0)
    assert (await _resend(env, agent.id, ident))[0] == 200


async def test_resent_events_count_for_the_storage_limit(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    monkeypatch.setattr(inbox_rows, "TRIM_STEP", 1)
    monkeypatch.setattr(inbox_rows, "MAX_ENDED_EVENT_BYTES", 2 * inbox_rows.ROW_BYTES)
    data = {"name": "n", "text": "t", "data": None}
    for _ in range(4):
        ident = await _failed_row(env, agent.id, "event", "machine", data)
    assert (await _resend(env, agent.id, ident))[0] == 200
    states = [i["state"] for i in await _items(env, agent.id)]
    assert states.count("queued") == 1
    assert states.count("failed") <= 2


async def test_the_files_stay_with_the_message_that_the_agent_read(
    chat_env: Env,
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    _, item, ref = await _message_with_file(env, agent.id, "Check the hall.")
    await _fail(env, agent.id, item["id"])
    _, new = await _resend(env, agent.id, item["id"])
    files = env.machine.files
    assert files is not None
    one = f"/files/{ref['id']}"
    of_new = f"/inbox/{new['id']}{one}"

    async def reads(*paths: str) -> list[int]:
        return [(await env.call(agent.id, "GET", p))[0] for p in paths]

    # The agent did not read the new item yet.
    assert await reads(one, f"/inbox/{item['id']}{one}", of_new) == [200, 200, 404]
    await env.read(agent.id)
    assert await reads(one, of_new) == [200, 200]

    async def delete(ident: str) -> None:
        await env.db(
            "DELETE FROM machine_inbox WHERE id = ? RETURNING id",
            int(ident.removeprefix("inbox-")),
        )
        await files.prune()

    # The file stays while one of the messages is there.
    await delete(item["id"])
    assert await reads(one, of_new) == [200, 200]
    await delete(new["id"])
    assert await env.db("SELECT 1 FROM machine_files") == []


async def test_an_agent_that_is_off_shows_no_resend(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    await env.submit(InvocationRequest(agent.id, "outside", text="m"))
    (item,) = await _waiting(env, agent.id)
    await _fail(env, agent.id, item["id"])

    async def shown() -> list[bool]:
        (listed,) = await _items(env, agent.id)
        response = await env.api.get(f"/api/agents/{agent.id}/machine/chat")
        (entry,) = (await response.json())["entries"]
        return [listed["resendable"], entry["resendable"]]

    assert await shown() == [True, True]
    await env.h.agents.set_enabled(agent.id, False)
    assert await shown() == [False, False]
    await env.h.agents.set_enabled(agent.id, True)
    assert await shown() == [True, True]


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


async def test_a_resend_keeps_the_stop_of_the_operator(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    await env.submit(InvocationRequest(agent.id, "outside", text="m"))
    (item,) = await _waiting(env, agent.id)
    await _fail(env, agent.id, item["id"])
    await env.machine.step(agent.id, "stop")
    await wait_until(lambda: agent.id not in env.machine._steps)
    assert await env.machine.held(agent.id)
    status, new = await _resend(env, agent.id, item["id"])
    assert status == 200
    harness = env.machine._harness
    assert harness is not None
    await wait_until(lambda: agent.id not in harness._waking)
    assert {i["status"] for i in env.fake.instances.values()} == {"Stopped"}
    (waits,) = await _waiting(env, agent.id)
    assert (waits["id"], waits["state"]) == (new["id"], "queued")


def test_the_migration_keeps_the_items(tmp_path: Path) -> None:
    (name,) = [
        f.name
        for f in default_source().iterdir()
        if f.name.endswith("_inbox_resend.sql")
    ]
    conn = connect(tmp_path / "db.sqlite")
    version = int(name.split("_")[0])
    migrate(conn, before(tmp_path, version))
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
    # Only this migration: a later one can add its own columns.
    migrate(conn, before(tmp_path, version + 1))
    (new,) = [dict(r) for r in conn.execute("SELECT * FROM machine_inbox")]
    assert new == {**old, "resent_from": None, "resent_as": None}
    assert names <= {r[0] for r in conn.execute(indexes)}
