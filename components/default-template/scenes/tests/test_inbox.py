"""The named inboxes and the room of the scenes, through their hagent-cli."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import hub
import pytest
from hub import Hub, Unix
from room import Member, Room, now

CLI = Path(__file__).parents[1] / "agent" / "hagent-cli"

type Json = dict[str, Any]
ROOM = f"room-{1:032x}"
AGENT = {"kind": "agent", "id": "first", "name": "First agent"}
SECOND = {"kind": "agent", "id": "second", "name": "Second agent"}
PERSON = {"kind": "person", "id": "robin", "name": "Robin"}


class Machine:
    """The hub with its socket, and hagent-cli as a program."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        # The test plays the second agent and the person.
        members = [Member(AGENT), Member(SECOND, can_hear=True)]
        self.room = Room(members, PERSON)
        changed = threading.Condition(threading.RLock())
        self.hub = Hub(AGENT, room=self.room, changed=changed)

    def cli(self, *words: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
        socket = str(self.folder / "s")
        return subprocess.run(  # noqa: S603 - our own program
            [sys.executable, str(CLI), *words],
            env=os.environ | {"HAGENT_SOCKET": socket},
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

    def json(self, *words: str) -> Json:
        done = self.cli("inbox", *words, "--json")
        assert done.returncode == 0, done.stderr
        found: Json = json.loads(done.stdout)
        return found

    def ids(self, *words: str) -> list[str]:
        return [i["id"] for i in self.json("read", *words)["items"]]

    def write(
        self, text: str, who: dict[str, str] = PERSON, *, mention: bool = False
    ) -> None:
        with self.hub.changed:
            named = [AGENT["id"]] if mention else []
            self.room.write(who, {"text": text, "mention": named})

    def end_lease(self, ident: str) -> None:
        self.hub.items[ident]["lease_until"] = now(-1)


@pytest.fixture
def machine(tmp_path: Path) -> Iterator[Machine]:
    found = Machine(tmp_path)
    server = Unix(str(tmp_path / "s"), found.hub)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    yield found
    server.shutdown()
    server.server_close()


def test_each_inbox_has_its_own_items(machine: Machine) -> None:
    door = machine.json("add", "door", "Open", "--inbox", "door", "--data", "[1]")
    assert door == {
        "id": door["id"],
        "inbox": "door",
        "created": True,
        "merged": False,
    }
    assert machine.ids() == []
    (item,) = machine.json("read", "--inbox", "door", "--limit", "1")["items"]
    assert (item["kind"], item["cause"], item["cause_text"]) == (
        "event",
        "machine",
        "door",
    )
    assert (item["inbox"], item["state"], item["attempt"]) == ("door", "leased", 1)
    data = item["data"]
    assert (data["name"], data["text"], data["data"]) == ("door", "Open", [1])
    assert (data["count"], data["first_at"]) == (1, data["last_at"])
    assert machine.json("ack", item["id"])["acked"] == [item["id"]]
    assert machine.hub.items[item["id"]]["state"] == "acked"


def test_a_key_makes_one_item_in_each_state(machine: Machine) -> None:
    first = machine.json("add", "a", "--key", "k")
    assert machine.json("add", "a", "--key", "k")["id"] == first["id"]
    assert machine.ids() == [first["id"]]
    machine.json("ack", first["id"])
    again = machine.json("add", "a", "--key", "k")
    assert (again["id"], again["created"]) == (first["id"], False)
    assert machine.json("add", "a", "--key", "k", "--inbox", "b")["created"]


def test_an_item_comes_back_after_its_lease_and_then_fails(machine: Machine) -> None:
    ident = machine.json("add", "a", "--inbox", "x")["id"]
    for _ in range(4):
        assert machine.ids("--inbox", "x") == [ident]
        assert machine.ids("--inbox", "x") == []
        machine.end_lease(ident)
    # A short lease of a service is a lease, not a return.
    assert machine.ids("--inbox", "x") == [ident]
    assert machine.json("renew", ident, "--seconds", "30")["state"] == "leased"
    assert machine.ids("--inbox", "x") == []
    machine.end_lease(ident)
    assert machine.ids("--inbox", "x") == []
    assert machine.cli("inbox", "ack", ident).returncode == 9


def test_the_errors_have_the_exit_codes_of_hagent(machine: Machine) -> None:
    ident = machine.json("add", "a")["id"]
    cases = {
        ("read", "--wait", "x"): 2,
        ("read", "--wait=-1"): 2,
        ("read", "--wait", "61"): 4,
        ("read", "--inbox", "Bad"): 4,
        ("read", "--nothing"): 2,
        ("add",): 2,
        ("add", "a", "b", "c"): 2,
        ("add", "a", "--key"): 2,
        ("add", "a", "--key", "k", "--merge"): 4,
        ("add", "x" * 121): 4,
        ("ack",): 2,
        ("ack", ident): 5,  # No read gave it to a reader.
        ("renew", ident): 2,
        ("renew", "inbox-99", "--seconds", "60"): 5,
    }
    for words, code in cases.items():
        done = machine.cli("inbox", *words)
        assert (done.returncode, done.stdout != "") == (code, words == ("ack", ident))
        assert done.stderr.startswith("error: ")
    assert machine.ids() == [ident]
    machine.json("ack", ident)
    assert machine.cli("inbox", "renew", ident, "--seconds", "60").returncode == 9


def test_too_many_waiting_items_are_an_error(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hub, "MAX_WAITING", 1)
    machine.json("add", "a", "--key", "k")
    machine.ids()  # A leased item waits too.
    assert machine.cli("inbox", "add", "b").returncode == 9
    assert machine.json("add", "a", "--key", "k")["created"] is False
    assert machine.json("add", "b", "--inbox", "x")["created"]


# The room: the test writes as a person or as the second agent.


def room(machine: Machine, *words: str, stdin: str = "") -> dict[str, Any]:
    done = machine.cli("room", *words, "--json", stdin=stdin)
    assert done.returncode == 0, done.stderr
    found: dict[str, Any] = json.loads(done.stdout)
    return found


def shown(machine: Machine) -> list[tuple[str, str, list[str]]]:
    machine.room.settle_mentions()
    return [
        (m["sender"]["name"], m["text"], [x["state"] for x in m["mentions"]])
        for m in machine.room.messages
    ]


def test_the_agent_and_a_second_agent_talk_in_a_room(machine: Machine) -> None:
    machine.write("I read this later.", SECOND)
    assert machine.ids() == []
    machine.write("Is it warm?", SECOND, mention=True)
    (item,) = machine.json("read")["items"]
    assert (item["kind"], item["cause"]) == ("room", "room")
    assert item["data"] == {
        "room": {"id": ROOM, "name": "House"},
        "message_id": 2,
        "sender": {"kind": "agent", "id": "second", "name": "Second agent"},
        "text": "Is it warm?",
    }
    posted = room(machine, "post", ROOM, "-", "--mention", "second", stdin="Yes.")
    assert [(m["state"], m["reason"]) for m in posted["mentions"]] == [
        ("waiting", None)
    ]
    machine.json("ack", item["id"])
    assert shown(machine) == [
        ("Second agent", "I read this later.", []),
        ("Second agent", "Is it warm?", ["done"]),
        ("First agent", "Yes.", ["waiting"]),
    ]
    # The second agent answers with no mention, so the talk ends.
    machine.write("Good.", SECOND)
    assert shown(machine)[2][2] == ["done"]
    assert machine.ids() == []


def test_a_question_needs_the_same_parts_as_in_hagent(machine: Machine) -> None:
    def ask(text: str, title: str, *labels: str) -> subprocess.CompletedProcess[str]:
        choices = [word for label in labels for word in ("--choice", label)]
        return machine.cli("message", "ask", text, "--title", title, *choices)

    for refused in (
        ask("Go?", "T", "Yes"),
        ask("Go?", "T", *"abcdefg"),
        ask("Go?", "T", "yes=Yes", "yes=No"),
        ask("Go?", "T", "Yes", "x" * 81),
        ask("Go?", " ", "Yes", "No"),
        ask("Go?", "x" * 121, "Yes", "No"),
        ask("", "T", "Yes", "No"),
    ):
        assert refused.returncode == 4, refused.stdout
        assert "bad_request" in refused.stderr
    assert machine.hub.messages == {}
    assert ask("Go?", "T", "yes=Yes", "No").returncode == 0
    (message,) = machine.hub.messages.values()
    assert message["kind"] == "question"
    assert message["choices"] == [
        {"id": "yes", "label": "Yes"},
        {"id": "choice-2", "label": "No"},
    ]
