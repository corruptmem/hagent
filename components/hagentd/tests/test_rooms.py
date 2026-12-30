"""Rooms: conversations of agents and people (TASK-268.2).

The channel calls go through the socket of a fake machine. The calls of a person
go through the management routes; a header stands in for the session.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.agents.retention import prune
from hagent_app.app import default_components
from hagent_app.common.people import PERSON, Person
from hagent_app.http.events import ChangeEvent
from hagent_app.http.server import _error_middleware
from hagent_app.link.protocol import LINK_SOURCES
from hagent_app.machine.component import MachineComponent
from hagent_app.machine.subscriptions_api import peer_wakes
from hagent_app.peers.component import PeersComponent
from hagent_app.rooms import store
from hagent_app.rooms.api import RoomsApi
from hagent_app.rooms.component import RoomsComponent
from hagent_app.router.models import SOURCES
from helpers.agents import definition
from helpers.sqlite_steps import count_steps
from test_machine_a2a import Port, _peers, _send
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
    for _ in range(500):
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


async def test_a_mention_never_goes_to_an_a2a_port(
    rooms: Rooms, a2a_port: Port
) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    status, found = await rooms.env.call(
        b.id, "PUT", "/ports/calls", {"port": a2a_port.port, "mode": "a2a"}
    )
    assert status == 201, found
    room = await rooms.room(a, b)
    await rooms.post(a, room, b)
    assert len(await rooms.items(b, wait=20)) == 1
    assert [r for r in a2a_port.requests if "message" in r[1]] == []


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


async def test_a_name_in_the_text_wakes_nobody(rooms: Rooms) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = await rooms.room(a, b)
    posted = await rooms.post(a, room, text=f"@Ben {b.id}")
    assert posted["mentions"] == []
    assert await rooms.env.db("SELECT 1 FROM invocations") == []


# ---------------------------------------------------------------- links


@pytest.mark.parametrize(
    ("change", "code"),
    [
        # The inviter cannot call the peer.
        (("Ada", "send_to", "Cid"), "peer_not_allowed"),
        (("Cid", "accept_from", "Ada"), "peer_not_accepted"),
        # The peer cannot call the inviter.
        (("Cid", "send_to", "Ada"), "peer_not_allowed"),
        (("Ada", "accept_from", "Cid"), "peer_not_accepted"),
        # The other member, in each direction.
        (("Ben", "send_to", "Cid"), "peer_not_allowed"),
        (("Cid", "accept_from", "Ben"), "peer_not_accepted"),
        (("Cid", "send_to", "Ben"), "peer_not_allowed"),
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


async def test_an_invite_does_not_say_that_an_agent_exists(rooms: Rooms) -> None:
    (a,) = await _linked(rooms.env, "Ada")
    other = await rooms.env.machine_agent(name="Other")
    room = await rooms.agent(a, "POST", "", {"name": "Work"}, 201)
    path = f"/{room['id']}/members"
    one = await rooms.agent(a, "POST", path, {"agent_id": other.id}, 403)
    two = await rooms.agent(a, "POST", path, {"agent_id": "nobody"}, 403)
    assert one["error"]["code"] == two["error"]["code"] == "peer_not_allowed"
    assert "Other" not in one["error"]["message"]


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


async def test_a_grant_does_not_cover_an_agent_that_joins_later(rooms: Rooms) -> None:
    """A person added Ada. Ada added Cid, so only the links permit their talk."""
    a, c = await _linked(rooms.env, "Ada", "Cid")
    room = await rooms.room(a)
    await rooms.agent(a, "POST", f"/{room}/members", {"agent_id": c.id})
    assert _codes(await rooms.post(a, room, c)) == {c.id: None}
    await _peers(rooms.env, c, accept_from=[])
    assert _codes(await rooms.post(a, room, c)) == {c.id: "peer_not_accepted"}
    # A person adds Cid again: the grant covers Ada now.
    await rooms.person("PUT", f"/{room}/members/{c.id}")
    assert _codes(await rooms.post(a, room, c)) == {c.id: None}


async def test_a_peer_reads_no_old_text_of_an_agent_that_left(rooms: Rooms) -> None:
    """Ben left. Cid has no link with Ben, so Cid does not read Ben."""
    a, b, c = [await rooms.env.machine_agent(name=n) for n in ("Ada", "Ben", "Cid")]
    await _peers(rooms.env, a, send_to=[c.id], accept_from=[c.id])
    await _peers(rooms.env, c, send_to=[a.id], accept_from=[a.id])
    room = await rooms.room(a, b)
    await rooms.post(b, room, text="from Ben")
    await rooms.post(a, room, text="from Ada")
    left = await rooms.agent(b, "POST", f"/{room}/leave")
    assert left == {"id": room, "left": True}
    await rooms.agent(a, "POST", f"/{room}/members", {"agent_id": c.id})
    page = await rooms.agent(c, "GET", f"/{room}/messages")
    assert [m["text"] for m in page["messages"]] == [None, "from Ada"]
    # A person can show the whole history.
    await rooms.person("PUT", f"/{room}/members/{c.id}")
    page = await rooms.agent(c, "GET", f"/{room}/messages")
    assert [m["text"] for m in page["messages"]] == ["from Ben", "from Ada"]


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


async def test_a_person_has_no_hourly_limit(rooms: Rooms) -> None:
    b = await rooms.env.machine_agent(name="Ben", peers={"max_per_hour": 1})
    room = await rooms.room(b)
    for _ in range(3):
        assert _codes(await rooms.say(room, b)) == {b.id: None}


async def test_a_person_removes_a_member(rooms: Rooms) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = await rooms.room(a, b)
    found = await rooms.person("DELETE", f"/{room}/members/{b.id}")
    assert [m["name"] for m in found["members"]] == ["Ada"]
    await rooms.agent(b, "GET", f"/{room}", status=404)
    assert _codes(await rooms.post(a, room, b)) == {b.id: "not_member"}
    await rooms.person("DELETE", f"/{room}/members/{b.id}", status=404)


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


@pytest.mark.parametrize("early", [True, False], ids=["before_put", "before_read"])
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


async def test_an_item_that_the_agent_has_stays_after_a_pause(rooms: Rooms) -> None:
    b = await rooms.env.machine_agent(name="Ben")
    room = await rooms.room(b)
    await rooms.say(room, b)
    (item,) = await rooms.items(b, wait=20)
    await rooms.person("PATCH", f"/{room}", {"paused": True})
    await rooms.env.db(
        "UPDATE machine_inbox SET lease_until = '2000-01-01T00:00:00+00:00'"
    )
    (again,) = await rooms.items(b)
    assert (again["id"], again["attempt"]) == (item["id"], 2)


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


async def test_a_mention_and_an_a2a_message_share_the_limit(rooms: Rooms) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben", max_per_hour=2)
    room = await rooms.room(a, b)
    path = f"/a2a/{b.id}/message:send"
    status, found = await rooms.env.call(a.id, "POST", path, _send())
    assert status == 200, found
    assert _codes(await rooms.post(a, room, b)) == {b.id: None}
    assert _codes(await rooms.post(a, room, b)) == {b.id: "peer_rate_limit"}
    status, found = await rooms.env.call(a.id, "POST", path, _send())
    assert "peer_rate_limit" in json.dumps(found)
    # The counts of the UI agree, and a room that goes does not give them back.
    await rooms.env.h.db.run(lambda c: c.execute("DELETE FROM room_members"))
    since = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    wakes = await rooms.env.h.db.run(lambda c: peer_wakes(c, b.id, since))
    assert wakes[a.id][1] == 2


async def test_a_call_to_an_a2a_port_counts_for_the_mentions(
    rooms: Rooms, a2a_port: Port
) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben", max_per_hour=1)
    status, found = await rooms.env.call(
        b.id, "PUT", "/ports/calls", {"port": a2a_port.port, "mode": "a2a"}
    )
    assert status == 201, found
    room = await rooms.room(a, b)
    path = f"/a2a/{b.id}/message:send"
    status, found = await rooms.env.call(a.id, "POST", path, _send())
    assert status == 200, found
    assert _codes(await rooms.post(a, room, b)) == {b.id: "peer_rate_limit"}


async def test_posts_at_the_same_time_do_not_pass_the_limit_together(
    rooms: Rooms,
) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben", max_per_hour=3)
    room = await rooms.room(a, b)
    path = f"/a2a/{b.id}/message:send"
    found = await asyncio.gather(
        *[rooms.post(a, room, b) for _ in range(5)],
        *[rooms.env.call(a.id, "POST", path, _send()) for _ in range(5)],
    )
    mentions = sum(_codes(m)[b.id] is None for m in found[:5])
    calls = sum("peer_rate_limit" not in json.dumps(m) for m in found[5:])
    assert mentions + calls == 3


async def test_the_app_gives_one_lock_to_each_path_of_the_limit() -> None:
    parts = default_components()
    (machine,) = [p for p in parts if isinstance(p, MachineComponent)]
    (peers,) = [p for p in parts if isinstance(p, PeersComponent)]
    (rooms,) = [p for p in parts if isinstance(p, RoomsComponent)]
    assert machine.rooms is rooms.service
    assert machine.peer_lock is peers.service.lock is rooms.service._lock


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


async def test_a_crash_before_the_item_loses_no_mention(rooms: Rooms) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = await rooms.room(a, b)
    await rooms.post(a, room, b)
    await rooms.queued(b)
    await rooms.env.rooms.stop()
    await rooms.env.router.stop()
    rows = await rooms.env.db("SELECT status FROM invocations")
    assert [r[0] for r in rows] == ["running"]
    await rooms.env.db("DELETE FROM machine_inbox WHERE kind = 'room'")
    await rooms.env.router.start(rooms.env.ctx)
    await rooms.env.rooms.start(rooms.env.ctx)
    assert len(await rooms.items(b, wait=20)) == 1


async def test_a_router_fault_for_one_mention_does_not_stop_the_others(
    rooms: Rooms,
) -> None:
    a, b, c = await _linked(rooms.env, "Ada", "Ben", "Cid")
    room = await rooms.room(a, b, c)
    service = rooms.env.rooms.service
    submit = service._submit
    assert submit is not None

    async def faulty(request: Any, **kwargs: Any) -> Any:
        if request.agent_id == b.id:
            raise RuntimeError
        return await submit(request, **kwargs)

    service._submit = faulty
    await rooms.post(a, room, b, c)
    assert len(await rooms.items(c, wait=20)) == 1
    service._submit = submit
    await rooms.post(a, room)
    assert len(await rooms.items(b, wait=20)) == 1


async def test_a_mention_does_not_replace_another_one(rooms: Rooms) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    data = b.definition.to_data()
    data["peers"] = {"send_to": [a.id], "accept_from": [a.id]}
    data["concurrency"] = {"max_unanswered": 1, "when_full": "replace_oldest"}
    await rooms.env.h.agents.update(b.id, AgentDefinition.from_json(json.dumps(data)))
    room = await rooms.room(a, b)
    await rooms.post(a, room, b, text="one")
    await rooms.post(a, room, b, text="two")
    await rooms.queued(b, 2)
    items = await rooms.items(b)
    assert [i["data"]["text"] for i in items] == ["one", "two"]


# --------------------------------------------------- the life of an agent


async def test_a_machine_that_the_operator_stopped_gets_the_item_later(
    rooms: Rooms,
) -> None:
    b = await rooms.env.machine_agent(name="Ben")
    room = await rooms.room(b)
    await rooms.env.machine.step(b.id, "stop")
    await _until(lambda: rooms.env.machine.held(b.id))
    await _waits_and_then_is_done(rooms, room, b)


async def test_a_mention_waits_when_the_machine_does_not_start(
    rooms: Rooms, monkeypatch: pytest.MonkeyPatch
) -> None:
    b = await rooms.env.machine_agent(name="Ben")
    room = await rooms.room(b)

    async def broken(_agent_id: str) -> None:
        raise OSError

    monkeypatch.setattr(rooms.env.machine, "ensure", broken)
    await _waits_and_then_is_done(rooms, room, b)


async def _waits_and_then_is_done(rooms: Rooms, room: str, b: Agent) -> None:
    """A mention waits while its machine is off. The agent handles it later."""

    async def state() -> tuple[str, str | None]:
        page = await rooms.person("GET", f"/{room}/messages")
        (mention,) = page["messages"][0]["mentions"]
        return mention["state"], mention["code"]

    assert _codes(await rooms.say(room, b)) == {b.id: None}
    await rooms.queued(b)
    await asyncio.sleep(0.3)
    assert await state() == ("waiting", None)
    (item,) = await rooms.items(b, wait=5)
    await rooms.env.ack(b.id, item["id"])
    assert await state() == ("done", None)


async def test_a_sub_agent_uses_no_room(rooms: Rooms) -> None:
    a, sub = await _linked(rooms.env, "Ada", "Sub")
    room = await rooms.agent(a, "POST", "", {"name": "W"}, 201)
    await rooms.env.db(
        "UPDATE agents SET parent_agent_id = ? WHERE id = ?", a.id, sub.id
    )
    path = f"/{room['id']}/members"
    refused = await rooms.agent(a, "POST", path, {"agent_id": sub.id}, 403)
    assert refused["error"]["code"] == "peer_sub_agent"
    refused = await rooms.person("PUT", f"/{room['id']}/members/{sub.id}", status=409)
    assert refused["error"]["code"] == "peer_sub_agent"
    refused = await rooms.agent(sub, "POST", "", {"name": "W"}, 403)
    assert refused["error"]["code"] == "peer_sub_agent"
    assert (await rooms.agent(sub, "GET", ""))["rooms"] == []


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


async def test_a_copy_is_in_no_room_and_a_restored_agent_stays(rooms: Rooms) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = await rooms.room(a, b)
    copy = await rooms.env.h.agents.create(
        AgentDefinition.from_json(
            json.dumps({**b.definition.to_data(), "name": "Ben 2"})
        )
    )
    assert _codes(await rooms.post(a, room, copy)) == {copy.id: "not_member"}
    await rooms.env.h.agents.restore(b.id, 2)
    assert _codes(await rooms.post(a, room, b)) == {b.id: None}


# ------------------------------------------------------------ management


async def test_the_list_holds_the_newest_message_and_the_unread_count(
    rooms: Rooms,
) -> None:
    a = await rooms.env.machine_agent(name="Ada")
    room = await rooms.room(a)
    await rooms.post(a, room, text="one")
    await rooms.post(a, room, text=f"the key is {SECRET}")
    await rooms.person(
        "POST", f"/{room}/messages", {"text": "mine"}, status=201, user="kim"
    )

    async def unread(user: str | None) -> int:
        (one,) = (await rooms.person("GET", "", user=user))["items"]
        assert one["newest"]["text"] == "mine"
        return cast("int", one["unread"])

    assert [await unread(u) for u in ("kim", "lee", None)] == [2, 3, 3]
    read = await rooms.person("PUT", f"/{room}/read", {"message_id": 1}, user="kim")
    assert (read["read"], read["unread"]) == (1, 1)
    # The mark does not go back, and it does not pass the newest message.
    await rooms.person("PUT", f"/{room}/read", {"message_id": 0}, user="kim")
    assert [await unread(u) for u in ("kim", "lee", None)] == [1, 3, 3]
    await rooms.person("PUT", f"/{room}/read", {"message_id": 99})
    assert [await unread(u) for u in ("kim", "lee", None)] == [1, 3, 0]
    await rooms.post(a, room)
    (one,) = (await rooms.person("GET", ""))["items"]
    assert one["unread"] == 1
    # No answer of the management API holds a secret that the app knows.
    assert SECRET not in json.dumps(await rooms.person("GET", f"/{room}/messages"))


async def test_each_change_publishes_an_event(rooms: Rooms) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = await rooms.room(a)
    await rooms.person("PUT", f"/{room}/members/{b.id}")
    await rooms.person("PATCH", f"/{room}", {"paused": True})
    await rooms.post(a, room)
    await rooms.person("PUT", f"/{room}/read", {"message_id": 1})
    await rooms.agent(a, "POST", f"/{room}/leave")
    assert [(e.topic, e.action, e.id) for e in rooms.events] == [
        ("rooms", action, room)
        for action in ("created", "members", "updated", "message", "read", "members")
    ]


async def test_the_history_has_pages_in_both_directions(rooms: Rooms) -> None:
    a = await rooms.env.machine_agent(name="Ada")
    room = await rooms.room(a)
    for n in range(1, 6):
        await rooms.post(a, room, text=str(n))

    async def page(query: str) -> tuple[str, Any, Any]:
        found = await rooms.agent(a, "GET", f"/{room}/messages?{query}")
        person = await rooms.person("GET", f"/{room}/messages?{query}")
        assert [m.pop("withheld_from") for m in person["messages"]] == [
            [] for _ in found["messages"]
        ]
        assert found == person
        text = "".join(m["text"] for m in found["messages"])
        return text, found["before"], found["after"]

    assert await page("limit=2") == ("45", 4, None)
    assert await page("limit=2&before=4") == ("23", 2, 3)
    assert await page("limit=2&before=2") == ("1", None, 1)
    assert await page("limit=2&after=1") == ("23", 2, 3)
    assert await page("limit=2&after=3") == ("45", 4, None)
    assert await page("after=5") == ("", None, None)
    for query in ("limit=0", "limit=201", "before=x", "before=1&after=1"):
        await rooms.agent(a, "GET", f"/{room}/messages?{query}", status=400)


@pytest.mark.parametrize(
    "body",
    [
        [],
        {},
        {"text": ""},
        {"text": " "},
        {"text": 1},
        {"text": "\ud800"},
        {"text": "x" * (store.MAX_TEXT + 1)},
        {"text": "x", "mention": "a"},
        {"text": "x", "mention": [1]},
        {"text": "x", "mention": [str(n) for n in range(store.MAX_MEMBERS + 1)]},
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


async def test_the_link_does_not_take_the_source_room() -> None:
    assert "room" in SOURCES
    assert "room" not in LINK_SOURCES


def test_the_default_limit_is_60_and_a_written_value_stays() -> None:
    data = definition()
    assert AgentDefinition.from_json(json.dumps(data)).peers.max_per_hour == 60
    data["peers"] = {"max_per_hour": 12}
    assert AgentDefinition.from_json(json.dumps(data)).peers.max_per_hour == 12


async def test_room_bytes_by_creator(
    rooms: Rooms, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "ROOM_BYTES", 2048, raising=False)
    monkeypatch.setattr(store, "MAX_OWNED", 2, raising=False)
    a, _ = await _linked(rooms.env, "Ada", "Ben")
    first, second = [
        (await rooms.agent(a, "POST", "", {"name": "W"}, 201))["id"] for _ in range(2)
    ]
    await rooms.post(a, first)
    await rooms.say(second, text="🎵" * 512)
    assert not await rooms.env.db("SELECT 1 FROM room_messages WHERE room_id=?", first)
    assert await rooms.env.db("SELECT 1 FROM room_messages WHERE room_id=?", second)
    await rooms.agent(a, "POST", "", {"name": "W"}, 409)


async def test_rooms_page_cost(rooms: Rooms) -> None:
    def run(c: sqlite3.Connection) -> None:
        c.execute(
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<4500)"
            " INSERT INTO rooms(id,name,creator_kind,created_at,changed_at)"
            " SELECT printf('room-%032d',i),'Work','person','2025','2025' FROM n"
        )
        found, steps = count_steps(c, lambda: store.rooms_for_person(c, ""))
        assert len(found["items"]) == store.DEFAULT_LIMIT
        # A page of 50 takes about 8,000. All rooms take more than 60 times that.
        assert steps < 20_000, steps

    await rooms.env.h.db.run(run)
    first = await rooms.person("GET", "")
    assert len(first["items"]) == 50
    second = await rooms.person("GET", "?offset=" + str(first["next_offset"]))
    assert not {r["id"] for r in first["items"]}.intersection(
        r["id"] for r in second["items"]
    )


async def test_room_allowance_follows_recent_changes(
    rooms: Rooms, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "MAX_OWNED", 1)
    a, _ = await _linked(rooms.env, "Ada", "Ben")
    room = (await rooms.agent(a, "POST", "", {"name": "Old"}, 201))["id"]
    old = (datetime.now(UTC) - timedelta(days=91)).isoformat()
    await rooms.env.db(
        "UPDATE rooms SET changed_at=?, created_at=? WHERE id=?", old, old, room
    )
    await rooms.agent(a, "POST", "", {"name": "New"}, 201)
    assert (await rooms.agent(a, "GET", f"/{room}"))["name"] == "Old"
    refused = await rooms.agent(a, "POST", "", {"name": "Third"}, 409)
    assert refused["error"]["code"] == "room_limit"
    assert "90 days" in refused["error"]["message"]
    assert refused["error"]["retry_after"] is None
