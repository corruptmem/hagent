"""TASK-266.2: the sources of inbox items that can name the inbox, and the ones
that always use ``default`` (design-machine section 5.7.6).

The tests play the agent on its real channel and the operator on the
management API. The router and the machine harness are the real ones.
"""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.router.models import InvocationRequest
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.migrations import before
from helpers.wait import polls, wait_until

# These names are fixtures.
from test_machine_chat import Env, _chat, _reply
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_requests import Env as RequestEnv
from test_machine_requests import env as request_env  # noqa: F401

VERSION = 20261224010231
BOX = "sensors"
RULE = "1 to 64 characters"


def _event(agent_id: str, trigger: str = "t1", **fields: Any) -> InvocationRequest:
    """An event of a trigger, as the scheduler makes it."""
    return InvocationRequest(
        agent_id,
        "event",
        data={
            "subscription": {"id": trigger, "event_type": "state_changed"},
            "trigger": {"id": trigger, "item_id": trigger, "type": "event"},
            "count": 1,
            "changes": [{"entity_id": "light.hall", "new_state": {"state": "on"}}],
        },
        caller={"subscription_id": trigger, "trigger_id": trigger},
        **fields,
    )


async def _until(check: Callable[[], Awaitable[bool]]) -> None:
    for _ in polls():
        if await check():
            return
        await asyncio.sleep(0.01)
    pytest.fail("the state never came")


async def _waits(env: Env, agent_id: str, inbox: str, count: int) -> None:
    """Wait until ``count`` items wait in the inbox."""
    sql = (
        "SELECT COUNT(*) AS n FROM machine_inbox WHERE agent_id = ? AND inbox = ?"
        " AND state = 'queued'"
    )

    async def ready() -> bool:
        return bool((await env.db(sql, agent_id, inbox))[0]["n"] == count)

    await _until(ready)


async def _ask(env: Env, agent_id: str, **fields: Any) -> dict[str, Any]:
    body = {
        "title": "Open the vent?",
        "text": "It is warm.",
        "choices": [{"id": "y", "label": "Yes"}, {"id": "n", "label": "No"}],
        **fields,
    }
    return await env.post(agent_id, body)


async def _answer(env: Env, agent_id: str, message_id: str) -> Any:
    url = f"/api/agents/{agent_id}/machine/messages/{message_id}/answer"
    response = await env.api.post(url, json={"choice": "y"})
    assert response.status == 200, await response.text()
    return await response.json()


async def _open_read(env: Env, agent_id: str, inbox: str) -> asyncio.Task[Any]:
    """A long poll that waits on the inbox now."""
    task = asyncio.create_task(env.read(agent_id, inbox=inbox, wait=25))
    rows = env.machine.inbox
    assert rows is not None
    await wait_until(lambda: rows._polls.get((agent_id, inbox), 0) > 0)
    return task


# ------------------------------------------------- triggers and invocations


async def test_a_trigger_and_an_invocation_go_to_their_inbox(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    poll = await _open_read(env, agent.id, BOX)
    await env.submit(_event(agent.id, inbox=BOX))
    (item,) = await asyncio.wait_for(poll, 30)
    assert (item["kind"], item["inbox"]) == ("trigger", BOX)
    call = InvocationRequest(agent.id, "invoke", data={"a": 1}, inbox=BOX)
    handle = await env.submit(call)
    (item,) = await env.read(agent.id, inbox=BOX, wait=25)
    assert (item["kind"], item["inbox"]) == ("invocation", BOX)
    # The routes with an item ID need no name, and the caller gets its result.
    path = f"/inbox/{item['id']}/result"
    assert (await env.call(agent.id, "POST", path, {"result": "done"}))[0] == 200
    assert (await asyncio.wait_for(handle.result(), 30)).status == "ok"
    assert await env.read(agent.id) == []


async def test_a_source_with_no_name_uses_default(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    await env.submit(_event(agent.id))
    await env.submit(InvocationRequest(agent.id, "invoke", data={"a": 1}))
    asked = await _ask(env, agent.id)
    assert asked["question"].get("inbox", "default") == "default"
    await _answer(env, agent.id, asked["id"])
    await _waits(env, agent.id, "default", 3)
    items = await env.read(agent.id)
    assert {(i["kind"], i["inbox"]) for i in items} == {
        ("trigger", "default"),
        ("invocation", "default"),
        ("answer", "default"),
    }


async def test_triggers_of_two_inboxes_never_merge(chat_env: Env) -> None:
    """Also one trigger whose inbox the operator changed: its waiting item
    stays where it is."""
    env = chat_env
    agent = await env.machine_agent()
    for inbox in ("default", BOX, "default", BOX):
        await env.submit(_event(agent.id, inbox=inbox))
    await env.submit(_event(agent.id, "t2", inbox=BOX))

    async def merged() -> bool:
        rows = await env.db("SELECT data FROM machine_inbox")
        return sum(int(json.loads(r["data"])["count"]) for r in rows) == 5

    await _until(merged)
    (first,) = await env.read(agent.id)
    assert first["data"]["count"] == 2
    assert [
        (i["data"]["data"]["trigger"]["id"], i["data"]["count"])
        for i in await env.read(agent.id, inbox=BOX)
    ] == [("t1", 2), ("t2", 1)]


@pytest.mark.parametrize("rule", ["refuse", "replace_oldest"])
async def test_an_inbox_never_blocks_another_one(chat_env: Env, rule: str) -> None:
    """Items that nobody reads fill one inbox. The operator, a trigger and an
    invocation still reach the other one, and none of them ends."""
    env = chat_env
    agent = await env.machine_agent(
        concurrency={"max_unanswered": 1, "when_full": rule}
    )
    held = await env.submit(InvocationRequest(agent.id, "invoke", inbox=BOX))
    await _waits(env, agent.id, BOX, 1)
    plain = await env.submit(InvocationRequest(agent.id, "invoke"))
    chat = await env.submit(_chat(agent.id, "Hello"))
    await _waits(env, agent.id, "default", 2)
    other = await env.submit(_event(agent.id, inbox="second"))
    await _waits(env, agent.id, "second", 1)
    assert not any(h.done() for h in (held, plain, chat, other))


async def test_unread_answers_do_not_stop_the_chat(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    for _ in range(10):
        asked = await _ask(env, agent.id, inbox=BOX)
        await _answer(env, agent.id, asked["id"])
    await _waits(env, agent.id, BOX, 10)
    # The queue of the inbox is full: the next answer fails, and its question
    # stays open.
    asked = await _ask(env, agent.id, inbox=BOX)
    path = f"/api/agents/{agent.id}/machine/messages/{asked['id']}/answer"
    refused = await env.api.post(path, json={"choice": "y"})
    assert refused.status == 429, await refused.text()
    assert (await refused.json())["error"]["code"] == "queue_full"
    _, now = await env.call(agent.id, "GET", f"/messages/{asked['id']}")
    assert now["question"]["state"] == "open"
    url = f"/api/agents/{agent.id}/chat/messages"
    response = await env.api.post(url, json={"text": "Hello"})
    assert response.status == 202, await response.text()
    (item,) = await env.read(agent.id, wait=25)
    assert (item["kind"], item["inbox"]) == ("message", "default")


def test_a_stored_request_keeps_its_inbox() -> None:
    request = _event("a" * 32, inbox=BOX)
    again = InvocationRequest.from_json(request.to_json())
    assert (again.inbox, again.queue_key) == (BOX, f"{'a' * 32}/inbox:{BOX}")
    # A row of an app before TASK-266.2 has no name.
    old = json.loads(request.to_json())
    del old["inbox"]
    plain = InvocationRequest.from_json(json.dumps(old))
    assert (plain.inbox, plain.queue_key) == ("default", "a" * 32)


# ------------------------------------------------------------- questions


async def test_the_answer_of_a_question_goes_to_its_inbox(chat_env: Env) -> None:
    """The answer reaches the service, and the chat shows the question as
    answered. The status of the agent is about ``default``."""
    env = chat_env
    agent = await env.machine_agent()
    asked = await _ask(env, agent.id, inbox=BOX)
    assert asked["question"]["inbox"] == BOX
    poll = await _open_read(env, agent.id, BOX)
    await _answer(env, agent.id, asked["id"])
    (item,) = await asyncio.wait_for(poll, 30)
    assert (item["kind"], item["inbox"]) == ("answer", BOX)
    assert item["data"]["message_id"] == asked["id"]
    assert await env.read(agent.id) == []
    # The service holds the item now.
    assert await env.machine.sensor_status(agent) == "idle"
    response = await env.api.get(f"/api/agents/{agent.id}/machine/chat")
    entries = {e["id"]: e for e in (await response.json())["entries"]}
    assert entries[asked["id"]]["question"]["state"] == "answered"
    shown = entries[item["id"]]
    assert (shown["role"], shown["inbox"]) == ("operator", BOX)


async def test_a_typed_answer_goes_to_the_inbox_of_the_question(
    chat_env: Env,
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    asked = await _ask(env, agent.id, inbox=BOX)
    pin = asked["pin"]["id"]
    # A reply that leaves the question open is a message to the agent.
    await _reply(env, agent.id, pin, "why?", unpin=False)
    (item,) = await env.read(agent.id, wait=25)
    assert (item["kind"], item["inbox"]) == ("message", "default")
    await _reply(env, agent.id, pin, "only half open", unpin=True)
    (item,) = await env.read(agent.id, inbox=BOX, wait=25)
    assert item["kind"] == "message"
    assert item["data"]["answers_question"] == asked["id"]
    assert await env.read(agent.id) == []


async def test_the_end_of_a_question_goes_to_its_inbox(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    ends = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    first = await _ask(env, agent.id, inbox=BOX, expires_at=ends)
    plain = await _ask(env, agent.id, expires_at=ends)
    polls = [await _open_read(env, agent.id, name) for name in (BOX, "default")]
    env.clock.shift += timedelta(minutes=6)
    assert env.machine.messages is not None
    await env.machine.messages.expire_questions()
    for poll, asked in zip(polls, (first, plain), strict=True):
        (item,) = await asyncio.wait_for(poll, 30)
        assert item["kind"] == "question_expired"
        assert item["data"]["message_id"] == asked["id"]


async def test_a_draft_names_the_inbox_when_it_becomes_a_question(
    chat_env: Env,
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    draft = await env.post(agent.id, {"text": "It is", "draft": True})
    path = f"/messages/{draft['id']}"
    body = {
        "text": "It is warm.",
        "final": True,
        "title": "Open the vent?",
        "choices": [{"id": "y", "label": "Yes"}, {"id": "n", "label": "No"}],
        "inbox": BOX,
    }
    status, asked = await env.call(agent.id, "PATCH", path, body)
    assert status == 200, asked
    assert asked["question"]["inbox"] == BOX
    await _answer(env, agent.id, draft["id"])
    (item,) = await env.read(agent.id, inbox=BOX, wait=25)
    assert item["kind"] == "answer"


async def test_a_bad_inbox_of_a_question_is_refused(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent()
    choices = [{"id": "y", "label": "Yes"}, {"id": "n", "label": "No"}]
    for body, text in (
        ({"choices": choices, "inbox": "A b"}, RULE),
        ({"choices": choices, "inbox": 5}, RULE),
        # Only the answer of a question goes to an inbox.
        ({"inbox": BOX}, "inbox needs choices"),
    ):
        full = {"title": "Vent", "text": "x", **body}
        status, found = await env.call(agent.id, "POST", "/messages", full)
        assert (status, found["error"]["code"]) == (400, "bad_request")
        assert text in found["error"]["message"]


# ------------------------------------------------------- access requests


async def _request(env: RequestEnv, agent: Agent, entity: str, **fields: Any) -> Any:
    body = {
        "kind": "ha_scope",
        "reason": "For the night mode.",
        "ha": {"read": {"entities": [entity]}},
        **fields,
    }
    return await env.call(agent, "POST", "/requests", body)


async def _decisions(env: RequestEnv, agent: Agent, query: str) -> list[Any]:
    _, body = await env.call(agent, "GET", f"/inbox{query}")
    return [
        (i["data"]["request_id"], i["data"]["decision"], i["inbox"])
        for i in body["items"]
    ]


async def _taken(env: RequestEnv) -> list[str]:
    rows = await env.db("SELECT id FROM machine_inbox WHERE state = 'leased'")
    return [f"inbox-{r['id']}" for r in rows]


async def test_each_end_of_a_request_goes_to_its_inbox(
    request_env: RequestEnv,
) -> None:
    env = request_env
    agent = await env.agent()
    found = []
    for entity in ("light.hall", "light.kitchen", "lock.front"):
        status, made = await _request(env, agent, entity, inbox=BOX)
        assert (status, made["inbox"]) == (201, BOX)
        found.append(made)
    approved, denied, old = found
    poll = asyncio.create_task(_decisions(env, agent, f"?inbox={BOX}&wait=25"))
    rows = env.machine.inbox
    assert rows is not None
    await wait_until(lambda: rows._polls.get((agent.id, BOX), 0) > 0)
    assert (await env.decide(agent, approved, "approve"))[0] == 200
    assert await asyncio.wait_for(poll, 30) == [(approved["id"], "approved", BOX)]
    assert (await env.decide(agent, denied, "deny"))[0] == 200
    assert await _decisions(env, agent, f"?inbox={BOX}") == [
        (denied["id"], "denied", BOX)
    ]
    await env.call(agent, "POST", "/inbox/ack", {"ids": await _taken(env)})
    env.clock.shift = timedelta(days=7, seconds=1)
    assert env.machine.requests is not None
    await env.machine.requests.expire()
    assert await _decisions(env, agent, f"?inbox={BOX}") == [
        (old["id"], "expired", BOX)
    ]
    assert await _decisions(env, agent, "") == []


async def test_a_request_with_no_name_and_a_bad_name(request_env: RequestEnv) -> None:
    env = request_env
    agent = await env.agent()
    status, body = await _request(env, agent, "light.hall", inbox="A b")
    assert (status, body["error"]["code"]) == (400, "bad_request")
    assert RULE in body["error"]["message"]
    _, made = await _request(env, agent, "light.hall")
    assert made["inbox"] == "default"
    # The same access again is the open request: its decision has one inbox.
    _, again = await _request(env, agent, "light.hall", inbox=BOX)
    assert (again["id"], again["inbox"]) == (made["id"], "default")
    assert (await env.decide(agent, made, "deny"))[0] == 200
    assert await _decisions(env, agent, "") == [(made["id"], "denied", "default")]
    assert await _decisions(env, agent, f"?inbox={BOX}") == []


# ------------------------------------------------------------- migration


def test_the_migration_gives_each_old_row_default(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, VERSION))
    conn.execute(
        "INSERT INTO agents (id, name, current_version, created_at, updated_at)"
        " VALUES ('a', 'A', 1, 'x', 'x')"
    )
    conn.execute(
        "INSERT INTO scheduler_runs (agent_id, item_id, source, due_at, at, status,"
        " missed_count) VALUES ('a', 't', 'schedule', 'x', 'x', 'submitted', 1)"
    )
    conn.commit()
    assert VERSION in migrate(conn, default_source())
    assert [r[0] for r in conn.execute("SELECT inbox FROM scheduler_runs")] == [
        "default"
    ]
    for table in ("machine_messages", "machine_requests"):
        columns = {
            r["name"]: r["dflt_value"]
            for r in conn.execute(f"PRAGMA table_info({table})")
        }
        assert columns["inbox"] == "'default'"
    conn.close()
