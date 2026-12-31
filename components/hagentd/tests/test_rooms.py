"""Rooms: conversations of agents and people (TASK-268.2).

The channel calls go through the socket of a fake machine. The calls of a person
go through the management routes; a header stands in for the session.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.agents.retention import prune
from hagent_app.common.people import PERSON, Person
from hagent_app.http.events import ChangeEvent
from hagent_app.http.server import _error_middleware
from hagent_app.rooms import store
from hagent_app.rooms.api import RoomsApi
from helpers.wait import polls
from test_machine_a2a import _peers
from test_machine_a2a import a2a_port as a2a_port  # noqa: PLC0414 - the fixture
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture

ROOM_ITEMS = "SELECT 1 FROM machine_inbox WHERE kind = 'room'"
SECRET = "sk-room-secret-value"


@dataclass
class Rooms:
    """The environment with the calls of a person."""

    env: Env
    api: TestClient[Any, Any]
    events: list[ChangeEvent] = field(default_factory=list)

    async def person(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        status: int = 200,
        user: str | None = None,
    ) -> Any:
        headers = {} if user is None else {"X-Test-User": user}
        response = await self.api.request(
            method, f"/api/rooms{path}", json=body, headers=headers
        )
        found = await response.json()
        assert response.status == status, found
        return found

    async def agent(
        self, agent: Agent, method: str, path: str, body: Any = None, status: int = 200
    ) -> Any:
        got, found = await self.env.call(agent.id, method, f"/rooms{path}", body)
        assert got == status, found
        return found

    async def room(self, *agents: Agent) -> str:
        """A room that a person made with these agents."""
        body = {"name": "Work", "agents": [a.id for a in agents]}
        return cast("str", (await self.person("POST", "", body, status=201))["id"])

    async def post(
        self, agent: Agent, room: str, *mention: Agent, text: str = "hello"
    ) -> Any:
        body = {"text": text, "mention": [a.id for a in mention]}
        return await self.agent(agent, "POST", f"/{room}/messages", body, 201)

    async def say(self, room: str, *mention: Agent, text: str = "hello") -> Any:
        body = {"text": text, "mention": [a.id for a in mention]}
        return await self.person("POST", f"/{room}/messages", body, status=201)

    async def items(self, agent: Agent, wait: int = 0) -> list[dict[str, Any]]:
        """The next room items of the agent, after at most ``wait`` seconds.
        A changed definition also makes a ``wake`` item: leave it out."""
        end = asyncio.get_running_loop().time() + wait
        while True:
            found = await self.env.read(agent.id)
            items = [i for i in found if i["kind"] == "room"]
            if items or asyncio.get_running_loop().time() >= end:
                return items
            await asyncio.sleep(0.02)

    async def queued(self, agent: Agent, count: int = 1) -> None:
        """Wait until the inbox of the agent holds ``count`` items."""

        async def there() -> bool:
            rows = await self.env.db(
                "SELECT COUNT(*) FROM machine_inbox WHERE agent_id = ?"
                " AND state = 'queued' AND kind = 'room'",
                agent.id,
            )
            return int(rows[0][0]) == count

        await _until(there)


async def _until(check: Callable[[], Awaitable[bool]]) -> None:
    for _ in polls():
        if await check():
            return
        await asyncio.sleep(0.02)
    pytest.fail("the state did not come")


@web.middleware
async def _session(request: web.Request, handler: Any) -> web.StreamResponse:
    user = request.headers.get("X-Test-User")
    if user is not None:
        request[PERSON] = Person(user, user.title())
    return cast("web.StreamResponse", await handler(request))


@pytest.fixture
async def rooms(env: Env) -> AsyncIterator[Rooms]:
    env.machine.submit = env.router.submit
    app = web.Application(middlewares=[_error_middleware, _session])
    app.add_routes(RoomsApi(env.rooms.service, lambda: [SECRET]).routes())
    api = TestClient(TestServer(app))
    await api.start_server()
    found = Rooms(env, api)
    events = env.rooms.service._events
    assert events is not None
    events.subscribe(found.events.append)
    try:
        yield found
    finally:
        await api.close()


async def _linked(env: Env, *names: str, **peers: Any) -> list[Agent]:
    """Machine agents with links in both directions between each pair."""
    agents = [await env.machine_agent(name=n) for n in names]
    ids = [a.id for a in agents]
    return [
        await _peers(
            env,
            a,
            send_to=[i for i in ids if i != a.id],
            accept_from=[i for i in ids if i != a.id],
            **peers,
        )
        for a in agents
    ]


def _codes(message: Any) -> dict[str, str | None]:
    return {m["agent_id"]: m["code"] for m in message["mentions"]}


# ------------------------------------------------------------- mentions


async def test_only_a_mentioned_agent_gets_an_item(rooms: Rooms) -> None:
    a, b, c = await _linked(rooms.env, "Ada", "Ben", "Cid")
    room = await rooms.agent(
        a, "POST", "", {"name": "Work", "agents": [b.id, c.id]}, 201
    )
    posted = await rooms.post(a, room["id"], b, text="Ben, look")
    assert posted["mentions"] == [
        {
            "agent_id": b.id,
            "name": "Ben",
            "state": "waiting",
            "code": None,
            "reason": None,
        }
    ]
    (item,) = await rooms.items(b, wait=20)
    assert (item["kind"], item["cause_text"]) == ("room", "Ada in Work")
    assert item["data"] == {
        "room": {"id": room["id"], "name": "Work"},
        "message_id": posted["id"],
        "sender": {"kind": "agent", "id": a.id, "name": "Ada"},
        "text": "Ben, look",
    }
    assert await rooms.items(c) == []
    # Everybody reads the message, and a mention without a wake wakes nobody.
    page = await rooms.agent(c, "GET", f"/{room['id']}/messages")
    assert [m["text"] for m in page["messages"]] == ["Ben, look"]
    await rooms.env.ack(b.id, item["id"])

    async def done() -> bool:
        page = await rooms.agent(c, "GET", f"/{room['id']}/messages")
        return bool(page["messages"][0]["mentions"][0]["state"] == "done")

    await _until(done)


async def test_a_refused_mention_keeps_the_message_and_the_other_mention(
    rooms: Rooms,
) -> None:
    a, b, c = await _linked(rooms.env, "Ada", "Ben", "Cid")
    room = await rooms.room(a, b, c)
    await rooms.env.h.agents.set_enabled(c.id, enabled=False)
    outside = await rooms.env.machine_agent(name="Out")
    body = {"text": "hi", "mention": [b.id, c.id, a.id, outside.id, "nobody"]}
    posted = await rooms.agent(a, "POST", f"/{room}/messages", body, 201)
    # An agent outside the room gives the answer of an agent that never was.
    assert _codes(posted) == {
        b.id: None,
        c.id: "peer_off",
        a.id: "peer_self",
        outside.id: "not_member",
        "nobody": "not_member",
    }
    assert [m["name"] for m in posted["mentions"]][3:] == [None, None]
    assert len(await rooms.items(b, wait=20)) == 1


# ---------------------------------------------------------------- links


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (("Ada", "send_to", "Cid"), "peer_not_allowed"),
        (("Ada", "accept_from", "Cid"), "peer_not_accepted"),
        (("Ben", "send_to", "Cid"), "peer_not_allowed"),
        (("Ben", "accept_from", "Cid"), "peer_not_accepted"),
    ],
)
async def test_an_agent_adds_a_peer_only_with_links_to_each_member(
    rooms: Rooms, change: tuple[str, str, str], code: str
) -> None:
    found = {x.name: x for x in await _linked(rooms.env, "Ada", "Ben", "Cid")}
    a, b, c = found["Ada"], found["Ben"], found["Cid"]
    who, side, other = change
    kept = [x.id for x in found.values() if x.name not in {who, other}]
    await _peers(rooms.env, found[who], **{side: kept})
    room = await rooms.agent(a, "POST", "", {"name": "Work", "agents": [b.id]}, 201)
    path = f"/{room['id']}/members"
    refused = await rooms.agent(a, "POST", path, {"agent_id": c.id}, 403)
    assert refused["error"]["code"] == code
    # The same rule holds for the first members, and a refusal makes no room.
    body = {"name": "Other", "agents": [b.id, c.id]}
    assert (await rooms.agent(a, "POST", "", body, 403))["error"]["code"] == code
    assert len((await rooms.person("GET", ""))["items"]) == 1
    await rooms.agent(c, "GET", f"/{room['id']}", status=404)
    assert await rooms.env.db("SELECT 1 FROM invocations") == []
    await _peers(
        rooms.env, found[who], **{side: [x.id for x in found.values() if x.name != who]}
    )
    joined = await rooms.agent(a, "POST", path, {"agent_id": c.id})
    assert [m["name"] for m in joined["members"]] == ["Ada", "Ben", "Cid"]


async def test_a_removed_link_stops_the_next_mention(rooms: Rooms) -> None:
    a, b, c = await _linked(rooms.env, "Ada", "Ben", "Cid")
    room = await rooms.agent(
        a, "POST", "", {"name": "Work", "agents": [b.id, c.id]}, 201
    )
    await _peers(rooms.env, b, accept_from=[c.id])
    posted = await rooms.post(a, room["id"], b, c, text="for you")
    assert _codes(posted) == {b.id: "peer_not_accepted", c.id: None}
    assert "peers.accept_from" in posted["mentions"][0]["reason"]
    assert await rooms.items(b) == []
    # The agent with no link does not read the text in the history either.
    path = f"/{room['id']}/messages"
    (hidden,) = (await rooms.agent(b, "GET", path))["messages"]
    assert (hidden["text"], hidden["withheld"], hidden["mentions"]) == (None, True, [])
    (seen,) = (await rooms.agent(c, "GET", path))["messages"]
    assert (seen["text"], seen["withheld"]) == ("for you", False)
    # The link back also counts: the answer of Ben wakes nobody.
    assert _codes(await rooms.post(b, room["id"], a)) == {a.id: "peer_not_accepted"}


async def test_only_a_person_sees_from_whom_a_message_is_withheld(
    rooms: Rooms,
) -> None:
    a, b, c = await _linked(rooms.env, "Ada", "Ben", "Cid")
    made = {"name": "Work", "agents": [b.id, c.id]}
    room = (await rooms.agent(a, "POST", "", made, 201))["id"]
    await _peers(rooms.env, b, accept_from=[c.id])
    posted = await rooms.post(a, room, c)
    path = f"/{room}/messages"
    (seen,) = (await rooms.person("GET", path))["messages"]
    assert seen["text"] == "hello"
    assert seen["withheld_from"] == [{"agent_id": b.id, "name": "Ben"}]
    # An agent must not learn which links another agent has.
    answers = [posted, *[await rooms.agent(x, "GET", path) for x in (a, b, c)]]
    assert "withheld_from" not in json.dumps(answers)
    assert "withheld_from" not in json.dumps(await rooms.agent(a, "GET", f"/{room}"))
    # The new grant of a person shows the text to the agent.
    await rooms.person("PUT", f"/{room}/members/{b.id}")
    (seen,) = (await rooms.person("GET", path))["messages"]
    assert seen["withheld_from"] == []


async def test_a_person_adds_any_agent_and_the_grant_holds_for_the_members_of_then(
    rooms: Rooms,
) -> None:
    a, b = [await rooms.env.machine_agent(name=n) for n in ("Ada", "Ben")]
    room = await rooms.room(a, b)
    assert _codes(await rooms.post(a, room, b)) == {b.id: None}
    assert _codes(await rooms.post(b, room, a)) == {a.id: None}
    # Cid has links with Ada only: Ada cannot bring Cid to Ben.
    c = await rooms.env.machine_agent(
        name="Cid", peers={"send_to": [a.id], "accept_from": [a.id]}
    )
    await _peers(rooms.env, a, send_to=[c.id], accept_from=[c.id])
    path = f"/{room}/members"
    refused = await rooms.agent(a, "POST", path, {"agent_id": c.id}, 403)
    assert refused["error"]["code"] == "peer_not_allowed"
    await rooms.person("PUT", f"/{room}/members/{c.id}")
    assert _codes(await rooms.post(c, room, b)) == {b.id: None}


# --------------------------------------------------------------- people


async def test_a_person_mentions_all_and_an_agent_cannot(rooms: Rooms) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = await rooms.room(a, b)
    body = {"text": "all", "mention_all": True}
    refused = await rooms.agent(a, "POST", f"/{room}/messages", body, 403)
    assert refused["error"]["code"] == "mention_all_not_allowed"
    assert (await rooms.person("GET", f"/{room}/messages"))["messages"] == []
    posted = await rooms.person(
        "POST", f"/{room}/messages", body, status=201, user="kim"
    )
    assert posted["sender"] == {"kind": "person", "id": "kim", "name": "Kim"}
    assert _codes(posted) == {a.id: None, b.id: None}
    for agent in (a, b):
        (item,) = await rooms.items(agent, wait=20)
        assert item["data"]["sender"] == posted["sender"]
        assert item["cause_text"] == "Kim in Work"


async def test_a_paused_room_wakes_nobody_and_keeps_its_posts(rooms: Rooms) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = await rooms.room(a, b)
    found = await rooms.person("PATCH", f"/{room}", {"paused": True})
    assert found["paused"] is True
    assert _codes(await rooms.post(a, room, b)) == {b.id: "room_paused"}
    assert _codes(await rooms.say(room, b)) == {b.id: "room_paused"}
    assert await rooms.env.db("SELECT 1 FROM invocations") == []
    page = await rooms.person("GET", f"/{room}/messages")
    assert len(page["messages"]) == 2
    # The room starts again, and the old posts wake nobody.
    found = await rooms.person("PATCH", f"/{room}", {"paused": False, "name": "New"})
    assert (found["paused"], found["name"]) == (False, "New")
    assert _codes(await rooms.post(a, room, b)) == {b.id: None}
    assert len(await rooms.items(b, wait=20)) == 1


async def _pause(rooms: Rooms, room: str, _a: Agent, _b: Agent) -> None:
    await rooms.person("PATCH", f"/{room}", {"paused": True})


async def _remove_receiver(rooms: Rooms, room: str, _a: Agent, b: Agent) -> None:
    await rooms.person("DELETE", f"/{room}/members/{b.id}")


async def _remove_sender(rooms: Rooms, room: str, a: Agent, _b: Agent) -> None:
    await rooms.person("DELETE", f"/{room}/members/{a.id}")


async def _unlink(rooms: Rooms, _room: str, _a: Agent, b: Agent) -> None:
    await _peers(rooms.env, b, accept_from=[])


async def _sender_off(rooms: Rooms, _room: str, a: Agent, _b: Agent) -> None:
    await rooms.env.h.agents.set_enabled(a.id, enabled=False)


@pytest.mark.parametrize("early", [False], ids=["before_read"])
@pytest.mark.parametrize(
    ("change", "code"),
    [
        (_pause, "room_paused"),
        (_remove_receiver, "not_member"),
        (_remove_sender, "not_member"),
        (_unlink, "peer_not_accepted"),
        (_sender_off, "peer_off"),
    ],
)
async def test_a_change_applies_to_a_mention_that_waits(
    rooms: Rooms, change: Any, code: str, early: bool
) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = (await rooms.agent(a, "POST", "", {"name": "W", "agents": [b.id]}, 201))[
        "id"
    ]
    service = rooms.env.rooms.service
    if early:
        # The router gets the mention only after the change.
        submit, service._submit = service._submit, None
        await rooms.post(a, room, b)
        await change(rooms, room, a, b)
        assert submit is not None
        await service.start(rooms.env.h.db, submit)
    else:
        await rooms.post(a, room, b)
        await rooms.queued(b)
        await change(rooms, room, a, b)
    assert await rooms.items(b) == []

    async def refused() -> bool:
        assert await rooms.items(b) == []
        page = await rooms.person("GET", f"/{room}/messages")
        (mention,) = page["messages"][0]["mentions"]
        return (mention["state"], mention["code"]) == ("refused", code)

    await _until(refused)
    assert await rooms.env.db(f"{ROOM_ITEMS} AND attempt > 0") == []
    # A change before the item goes in makes no item, and starts no machine.
    assert len(await rooms.env.db(ROOM_ITEMS)) == (0 if early else 1)


# ---------------------------------------------------------- no disclosure


async def test_a_room_does_not_exist_for_an_agent_outside(rooms: Rooms) -> None:
    a, b, c = await _linked(rooms.env, "Ada", "Ben", "Cid")
    room = await rooms.room(a, b)
    await rooms.post(a, room, text="secret plan")
    calls = [
        ("GET", "", None),
        ("GET", "/messages", None),
        ("POST", "/messages", {"text": "hi", "mention": [b.id]}),
        ("POST", "/members", {"agent_id": a.id}),
        ("POST", "/members", {"agent_id": c.id}),
        ("POST", "/leave", None),
    ]
    for method, tail, body in calls:
        real = await rooms.env.call(c.id, method, f"/rooms/{room}{tail}", body)
        fake = await rooms.env.call(c.id, method, f"/rooms/room-{'0' * 32}{tail}", body)
        assert real == fake
        assert real[0] == 404
    assert (await rooms.agent(c, "GET", ""))["rooms"] == []
    # A body value does not make Cid another agent.
    body = {"text": "hi", "sender": a.id}
    status, _ = await rooms.env.call(a.id, "POST", f"/rooms/{room}/messages", body)
    assert status == 400
    assert len((await rooms.person("GET", f"/{room}/messages"))["messages"]) == 1


# ---------------------------------------------------------------- limit


async def test_two_agents_that_always_answer_stop_at_the_hourly_limit(
    rooms: Rooms,
) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben", max_per_hour=3)
    room = await rooms.room(a, b)
    sent, one, two = 0, a, b
    for _ in range(20):
        code = _codes(await rooms.post(one, room, two))[two.id]
        if code is not None:
            break
        sent += 1
        (item,) = await rooms.items(two, wait=20)
        await rooms.env.ack(two.id, item["id"])
        one, two = two, one
    assert (sent, code) == (6, "peer_rate_limit")
    assert await rooms.items(two) == []


async def test_the_runaway_limits(
    rooms: Rooms, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "MAX_POSTS", 2)
    monkeypatch.setattr(store, "MAX_ROOMS", 1)
    monkeypatch.setattr(store, "MAX_MEMBERS", 1)
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = (await rooms.agent(a, "POST", "", {"name": "W"}, 201))["id"]
    again = await rooms.agent(a, "POST", "", {"name": "W"}, 429)
    assert again["error"]["code"] == "rate_limited"
    # The limit is for 24 hours, not for the life of the agent.
    old = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
    await rooms.env.db("UPDATE rooms SET created_at = ?", old)
    await rooms.agent(a, "POST", "", {"name": "W"}, 201)
    full = await rooms.agent(a, "POST", f"/{room}/members", {"agent_id": b.id}, 409)
    assert full["error"]["code"] == "room_full"
    await rooms.person("PUT", f"/{room}/members/{b.id}", status=409)
    for _ in range(2):
        await rooms.post(a, room)
    await rooms.agent(a, "POST", f"/{room}/messages", {"text": "x"}, 429)
    # A person posts on.
    await rooms.say(room)


# ---------------------------------------------------------------- crash


async def _restart(rooms: Rooms) -> None:
    """Stop the rooms and the router, and start them again."""
    env = rooms.env
    await env.rooms.stop()
    await env.router.stop()
    await env.router.start(env.ctx)
    await env.rooms.start(env.ctx)


async def test_a_crash_before_the_submit_loses_no_mention(rooms: Rooms) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = await rooms.room(a, b)
    rooms.env.rooms.service._submit = None
    posted = await rooms.post(a, room, b)
    assert posted["mentions"][0]["state"] == "waiting"
    assert await rooms.env.db("SELECT 1 FROM invocations") == []
    await _restart(rooms)
    (item,) = await rooms.items(b, wait=20)
    assert item["data"]["message_id"] == posted["id"]
    await _restart(rooms)
    assert await rooms.items(b) == []
    assert len(await rooms.env.db(ROOM_ITEMS)) == 1


async def test_a_crash_after_the_submit_makes_no_second_item(rooms: Rooms) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = await rooms.room(a, b)
    await rooms.post(a, room, b)
    await rooms.queued(b)
    # The app stopped before it wrote that the router has the mention.
    await rooms.env.db("UPDATE room_mentions SET state = 'pending'")
    await _restart(rooms)
    (item,) = await rooms.items(b, wait=20)
    assert len(await rooms.env.db(ROOM_ITEMS)) == 1
    states = await rooms.env.db("SELECT state FROM room_mentions")
    assert [r["state"] for r in states] == ["sent"]
    # The invocation waits for the item again after the restart.
    await rooms.env.ack(b.id, item["id"])

    async def ended() -> bool:
        rows = await rooms.env.db("SELECT status FROM invocations")
        return [r[0] for r in rows] == ["ok"]

    await _until(ended)


# --------------------------------------------------- the life of an agent


async def test_a_deleted_agent_leaves_and_its_messages_stay(rooms: Rooms) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = (await rooms.agent(a, "POST", "", {"name": "W", "agents": [b.id]}, 201))[
        "id"
    ]
    await rooms.post(a, room, text="bye")
    await rooms.env.h.agents.delete(a.id)
    found = await rooms.agent(b, "GET", f"/{room}")
    assert [m["name"] for m in found["members"]] == ["Ben"]
    assert found["creator"] == {"kind": "agent", "id": a.id, "name": "Ada"}
    page = await rooms.agent(b, "GET", f"/{room}/messages")
    assert page["messages"][0]["sender"]["name"] == "Ada"
    assert _codes(await rooms.post(b, room, a)) == {a.id: "not_member"}
    await rooms.person("PUT", f"/{room}/members/{a.id}", status=404)
    # The last agent leaves: the room stays for the people.
    await rooms.agent(b, "POST", f"/{room}/leave")
    found = await rooms.person("GET", f"/{room}")
    assert (found["members"], found["newest"]["text"]) == ([], "hello")


# ------------------------------------------------------------ management


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"text": "\ud800"},
        {"text": "x" * (store.MAX_TEXT + 1)},
        {"text": "x", "mention_all": 1},
    ],
)
async def test_a_bad_post_is_refused(rooms: Rooms, body: Any) -> None:
    a = await rooms.env.machine_agent(name="Ada")
    room = await rooms.room(a)
    path = f"/{room}/messages"
    refused = await rooms.agent(a, "POST", path, body, 400)
    assert refused["error"]["code"] == "bad_request"
    await rooms.person("POST", path, body, status=400)
    await rooms.agent(a, "POST", path, {"text": "x" * store.MAX_TEXT}, 201)


# ------------------------------------------------------------- the rest


@pytest.mark.usefixtures("small_numbers")
async def test_the_prune_deletes_old_messages_and_empty_old_rooms(
    rooms: Rooms,
) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = await rooms.room(a, b)
    await rooms.post(a, room, b, text="old")
    empty = await rooms.room()
    now = datetime.now(UTC)
    await prune(rooms.env.h.db, now + timedelta(days=89), pause=0)
    assert len((await rooms.person("GET", ""))["items"]) == 2
    await prune(rooms.env.h.db, now + timedelta(days=91), pause=0)
    (left,) = (await rooms.person("GET", ""))["items"]
    assert (left["id"], left["newest"], left["unread"]) == (room, None, 0)
    assert left["id"] != empty
    assert await rooms.env.db("SELECT 1 FROM room_mentions") == []
    # The numbers go on after the prune.
    assert (await rooms.post(a, room))["id"] == 2


async def test_a_peer_reads_no_old_text_of_an_agent_that_left(rooms: Rooms) -> None:
    """Ben left. Cid has no link with Ben, so Cid does not read Ben."""
    a, b, c = [await rooms.env.machine_agent(name=n) for n in ("Ada", "Ben", "Cid")]
    await _peers(rooms.env, a, send_to=[c.id], accept_from=[c.id])
    await _peers(rooms.env, c, send_to=[a.id], accept_from=[a.id])
    room, other = await rooms.room(a, b), await rooms.room(a, b)
    await rooms.post(b, room, text="from Ben")
    await rooms.post(a, room, text="from Ada")
    left = await rooms.agent(b, "POST", f"/{room}/leave")
    assert left == {"id": room, "left": True}
    # Ben left one room and stays in the other one.
    await rooms.post(b, other)
    await rooms.agent(a, "POST", f"/{room}/members", {"agent_id": c.id})
    page = await rooms.agent(c, "GET", f"/{room}/messages")
    assert [m["text"] for m in page["messages"]] == [None, "from Ada"]
    # A person can show the whole history.
    await rooms.person("PUT", f"/{room}/members/{c.id}")
    page = await rooms.agent(c, "GET", f"/{room}/messages")
    assert [m["text"] for m in page["messages"]] == ["from Ben", "from Ada"]
