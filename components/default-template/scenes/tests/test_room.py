"""The rules of the room of the scenes. They are the ones of hagent."""

from __future__ import annotations

import json
from typing import Any

from room import Created, Member, Room
from test_inbox import (  # noqa: F401 - a fixture
    AGENT,
    PERSON,
    ROOM,
    Machine,
    machine,
    room,
)

ANN = {"kind": "person", "id": "u1", "name": "Ann"}
A, B = ({"kind": "agent", "id": i, "name": i.upper()} for i in "ab")


class Talk:
    """A room with two agents and a clock."""

    def __init__(self) -> None:
        self.at = 0.0
        self.got: dict[str, list[dict[str, Any]]] = {"a": [], "b": []}
        members = [Member(A, self.inbox("a")), Member(B, self.inbox("b"))]
        self.room = Room(members, ANN, clock=lambda: self.at)
        for ident in "ab":
            self.room.hearing(ident, {"hears": True})

    def inbox(self, ident: str) -> Any:
        def put(kind: str, data: dict[str, Any], _cause: str) -> dict[str, Any]:
            item = {"kind": kind, "data": data, "state": "queued"}
            self.got[ident].append(item)
            return item

        return put

    def say(self, who: dict[str, str], text: str = "Hi", *mention: str) -> Created:
        answer = self.room.write(who, {"text": text, "mention": list(mention)})
        assert isinstance(answer, Created)
        return answer

    def later(self, seconds: float) -> None:
        self.at += seconds
        self.room.tick()

    def news(self, ident: str) -> list[tuple[int, int, int]]:
        found = [i["data"] for i in self.got[ident] if i["kind"] == "room_news"]
        return [(d["from"], d["to"], d["count"]) for d in found]


def test_old_messages_and_deaf_agents() -> None:
    room = Room([Member(A, Talk().inbox("a"))], ANN)
    room.write(ANN, {"text": "Old"})
    room.tick()
    assert not room.waits(room.members["a"])
    room.hearing("a", {"hears": True})
    assert not room.waits(room.members["a"])
    room.write(ANN, {"text": "New"})
    room.hearing("a", {"hears": False})
    room.hearing("a", {"hears": True})  # A restart keeps the news.
    assert room.waits(room.members["a"])
    room.members["a"].hears = "mentions"
    assert not room.waits(room.members["a"])


def test_only_a_person_ends_the_quiet_state() -> None:
    talk = Talk()
    for number in range(29):
        talk.say((A, B)[number % 2])
    talk.later(5)
    before = talk.news("a")
    talk.got["a"][-1]["state"] = "acked"
    assert [m["code"] for m in talk.say(B, "Yes?", "a")["mentions"]] == ["room_quiet"]
    talk.later(4000)
    refused = talk.say(B, "You?", "a")
    assert [m["code"] for m in refused["mentions"]] == ["room_quiet"]
    talk.room.react(ANN, "1", "👍")
    talk.later(4000)
    assert talk.room.quiet
    assert talk.news("a") == before
    talk.say(ANN)
    talk.later(5)
    # The messages of the quiet time are part of the next news.
    assert talk.news("a")[-1] == (30, 32, 3)


def test_the_agent_hears_the_room(machine: Machine) -> None:  # noqa: F811
    assert room(machine, "hearing", "on") == {"hears": True}
    assert machine.cli("room", "hearing", "maybe").returncode == 2
    machine.room.quiet_seconds = 0
    machine.write("It is warm.")
    assert machine.room.waits(machine.room.members[AGENT["id"]])
    (item,) = machine.json("read")["items"]
    assert (item["kind"], item["data"]["from"], item["data"]["to"]) == (
        "room_news",
        1,
        1,
    )
    me, second = json.loads(machine.cli("room", "get", ROOM, "--json").stdout)[
        "members"
    ]
    assert me["can_hear"] is second["can_hear"] is True
