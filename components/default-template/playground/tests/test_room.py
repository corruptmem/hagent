"""The rules of the room of the playground. They are the ones of hagent."""

from __future__ import annotations

import json
from typing import Any

import pytest
from room import Created, Member, RefusedError, Room
from test_inbox import ROOM, Machine, machine, room  # noqa: F401 - a fixture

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


def test_the_news_come_after_a_break() -> None:
    talk = Talk()
    talk.say(ANN)
    talk.later(4)
    talk.say(A)
    talk.later(4)
    # An own message does not make the news of an agent wait longer.
    assert talk.news("a") == [(1, 1, 1)]
    assert talk.news("b") == []
    talk.later(1)
    assert talk.news("b") == [(1, 2, 2)]
    # A queued item grows, and a leased one does not.
    talk.say(ANN)
    talk.later(5)
    assert talk.news("b") == [(1, 3, 3)]
    talk.got["b"][0]["state"] = "leased"
    talk.say(ANN)
    talk.later(5)
    assert talk.news("b") == [(1, 3, 3), (4, 4, 1)]


def test_the_news_never_wait_longer_than_the_limit() -> None:
    talk = Talk()
    for _ in range(8):
        talk.say(ANN)
        talk.later(4)
    assert talk.news("a") == [(1, 8, 8)]


def test_a_mention_and_an_own_message_are_no_news() -> None:
    talk = Talk()
    talk.say(ANN, "You?", "a")
    talk.later(5)
    assert [i["kind"] for i in talk.got["a"]] == ["room"]
    assert talk.news("b") == [(1, 1, 1)]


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


def test_slow_agents_never_make_the_room_quiet() -> None:
    talk = Talk()
    for number in range(60):
        talk.say((A, B)[number % 2])
        talk.later(130)
    assert not talk.room.quiet


def test_a_reaction_comes_and_goes(machine: Machine) -> None:  # noqa: F811
    machine.act("room", {"text": "It is warm.", "as": "person"})
    for _ in range(2):
        found = room(machine, "react", ROOM, "1", "👍")
    by = [{"kind": "agent", "id": "playground", "name": "Playground"}]
    assert found["reactions"] == [{"emoji": "👍", "by": by}]
    machine.act("react", {"id": 1, "emoji": "👍"})
    (shown,) = machine.hub.state(None, None, "")["room"]
    assert [b["id"] for b in shown["reactions"][0]["by"]] == ["playground", "developer"]
    machine.act("react", {"id": 1, "emoji": "👍"})
    assert room(machine, "unreact", ROOM, "1", "👍")["reactions"] == []
    assert room(machine, "unreact", ROOM, "1", "👍")["reactions"] == []
    assert machine.ids() == []
    cases = {
        ("1", "yes"): 4,
        ("1", "👍 👍"): 4,
        ("7", "👍"): 5,
        ("x", "👍"): 5,
        ("1",): 2,
    }
    for words, code in cases.items():
        assert machine.cli("room", "react", ROOM, *words).returncode == code, words
    for number, emoji in enumerate("👍🎉👀✅🔥🙂"):
        code = machine.cli("room", "react", ROOM, "1", emoji).returncode
        assert code == (0 if number < 5 else 4)


def test_the_agent_hears_the_room(machine: Machine) -> None:  # noqa: F811
    assert not machine.hub.state(None, None, "")["hears"]
    assert room(machine, "hearing", "on") == {"hears": True}
    assert machine.cli("room", "hearing", "maybe").returncode == 2
    machine.hub.room.quiet_seconds = 0
    machine.act("room", {"text": "It is warm.", "as": "person"})
    assert machine.hub.state(None, None, "")["collects"]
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
    # The program says it again after each start.
    machine.act("stop", {})
    assert not machine.hub.state(None, None, "")["hears"]


def test_a_wrong_body_is_refused() -> None:
    bodies: tuple[Any, ...] = ({}, {"hears": "yes"}, [])
    for body in bodies:
        with pytest.raises(RefusedError):
            Talk().room.hearing("a", body)
