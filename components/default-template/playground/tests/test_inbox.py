"""The named inboxes and the room of the playground, through its hagent-cli."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import hub as playground
import pytest
from hub import ChannelHandler, Hub, Unix
from room import RefusedError, now

CLI = Path(__file__).parents[1] / "agent" / "hagent-cli"

type Json = dict[str, Any]
ROOM = f"room-{1:032x}"


def always() -> bool:
    return True


class Machine:
    """The hub with its socket, and hagent-cli as a program."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.hub = Hub()
        self.started()

    def started(self) -> None:
        """run.py started the agent again."""
        (self.folder / "control.done").write_text(str(self.hub.orders))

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

    def act(self, action: str, body: Json) -> None:
        with self.hub.changed:
            self.hub.act(action, body)

    def end_lease(self, ident: str) -> None:
        self.hub.items[ident]["lease_until"] = now(-1)


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Machine]:
    monkeypatch.setattr(playground, "IPC", tmp_path)
    found = Machine(tmp_path)
    monkeypatch.setattr(playground, "hub", found.hub)
    server = Unix(str(tmp_path / "s"), ChannelHandler)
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
    machine.hub.last_read = -playground.AWAY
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
    # The page shows it, and the model does not work on it.
    state = machine.hub.state(None, None, "")
    assert [(i["inbox"], i["state"]) for i in state["inboxes"]] == [("door", "leased")]
    assert not state["busy"]
    assert not state["connected"]  # Only a read of `default` shows a live agent.
    assert machine.json("ack", item["id"])["acked"] == [item["id"]]
    assert machine.hub.state(None, None, "")["inboxes"] == []


def test_an_event_of_default_waits_for_the_model(machine: Machine) -> None:
    machine.json("add", "tank-low", "8 %")
    state = machine.hub.state(None, None, "")
    assert state["busy"]
    assert state["inboxes"] == []
    assert [b["text"] for b in state["beside"]] == ["tank-low\n8 %"]


def test_a_key_makes_one_item_in_each_state(machine: Machine) -> None:
    first = machine.json("add", "a", "--key", "k")
    assert machine.json("add", "a", "--key", "k")["id"] == first["id"]
    assert machine.ids() == [first["id"]]
    machine.json("ack", first["id"])
    again = machine.json("add", "a", "--key", "k")
    assert (again["id"], again["created"]) == (first["id"], False)
    assert machine.json("add", "a", "--key", "k", "--inbox", "b")["created"]


def test_a_merge_changes_only_a_waiting_item_with_no_key(machine: Machine) -> None:
    kept = machine.json("add", "level", "1", "--key", "k")
    first = machine.json("add", "level", "2", "--merge")
    second = machine.json("add", "level", "3", "--merge")
    assert second == {**first, "created": False, "merged": True}
    items = machine.json("read")["items"]
    assert [i["id"] for i in items] == [kept["id"], first["id"]]
    assert [(i["data"]["text"], i["data"]["count"]) for i in items] == [
        ("1", 1),
        ("3", 2),
    ]
    assert machine.json("add", "level", "4", "--merge")["created"]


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


def test_a_long_poll_gets_a_new_item(machine: Machine) -> None:
    found: list[str] = []
    words = ("--inbox", "x", "--wait", "20")
    reader = threading.Thread(target=lambda: found.extend(machine.ids(*words)))
    reader.start()
    time.sleep(0.5)
    ident = machine.json("add", "a", "--inbox", "x")["id"]
    reader.join(10)
    assert found == [ident]


def test_a_stop_keeps_the_items_of_the_other_inboxes(machine: Machine) -> None:
    ours = machine.json("add", "a")["id"]
    other = machine.json("add", "b", "--inbox", "x")["id"]
    assert machine.ids("--inbox", "x") == [other]
    machine.act("stop", {})
    # The old programs still run: they take nothing and they add nothing.
    assert machine.ids("--inbox", "x") == []
    assert machine.cli("inbox", "add", "late").returncode == 10
    machine.started()
    assert machine.hub.items[ours]["state"] == "acked"
    assert machine.ids("--inbox", "x") == [other]


def test_a_new_chat_drops_each_item(machine: Machine) -> None:
    machine.json("add", "b", "--inbox", "x", "--key", "k")
    machine.act("reset", {})
    machine.started()
    assert machine.ids("--inbox", "x") == []
    assert machine.json("add", "b", "--inbox", "x", "--key", "k")["created"]


def test_the_agent_gives_an_item_back_at_its_stop(machine: Machine) -> None:
    machine.act("send", {"text": "Hello"})
    (ident,) = machine.ids()
    machine.json("renew", ident, "--seconds", "30")
    assert machine.ids() == [ident]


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
    monkeypatch.setattr(playground, "MAX_WAITING", 1)
    machine.json("add", "a", "--key", "k")
    machine.ids()  # A leased item waits too.
    assert machine.cli("inbox", "add", "b").returncode == 9
    assert machine.json("add", "a", "--key", "k")["created"] is False
    assert machine.json("add", "b", "--inbox", "x")["created"]


def test_the_text_output_and_the_forms_of_an_argument(machine: Machine) -> None:
    done = machine.cli(
        "inbox", "add", "a", "-", "--inbox=x", '--data={"b": [1, "c"]}', stdin="1\n2\n"
    )
    assert done.stdout.endswith("created: true\ninbox: x\nmerged: false\n")
    text = machine.cli("inbox", "read", "--inbox", "x").stdout
    assert text.startswith("dropped: 0\nitems:\n  - id: inbox-")
    assert "      text: |\n        1\n        2\n" in text
    assert '      data:\n        b: [1,"c"]\n' in text
    assert "deadline" not in text


def test_each_other_command_says_that_it_does_nothing(machine: Machine) -> None:
    for words in (
        ["message", "post", "Hi"],
        ["inbox", "get", "x"],
        ["room", "create", "x"],
        ["agent", "list-ports"],
        ["help", "ha"],
    ):
        done = machine.cli(*words)
        assert (done.returncode, done.stdout) == (1, "")
        assert "Nothing was sent" in done.stderr.replace("\n", " ")
    # A wrong command gives a usage error, as in the real program.
    for words in (["read", "--inbox", "x"], ["inbox"], ["inbox", "list"], ["--x"]):
        done = machine.cli(*words)
        assert (done.returncode, done.stdout) == (2, "")
        assert "hagent-cli inbox read" in done.stderr
    for words in ([], ["help"], ["inbox", "add", "--help"], ["help", "room", "post"]):
        done = machine.cli(*words)
        assert done.returncode == 0
        assert "inbox add NAME" in done.stdout
        assert "room post ROOM TEXT" in done.stdout


def test_no_channel_is_exit_3(tmp_path: Path) -> None:
    done = subprocess.run(  # noqa: S603 - our own program
        [sys.executable, str(CLI), "inbox", "read"],
        env=os.environ | {"HAGENT_SOCKET": str(tmp_path / "none")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode, done.stdout) == (3, "")


def test_a_body_that_is_no_object_is_refused(machine: Machine) -> None:
    with pytest.raises(RefusedError):
        machine.hub.channel("POST", "/inbox/items", {}, ["a"], always)


# The room: the developer writes as a person or as the second agent.


def room(machine: Machine, *words: str, stdin: str = "") -> dict[str, Any]:
    done = machine.cli("room", *words, "--json", stdin=stdin)
    assert done.returncode == 0, done.stderr
    found: dict[str, Any] = json.loads(done.stdout)
    return found


def shown(machine: Machine) -> list[tuple[str, str, list[str]]]:
    """The room on the page."""
    return [
        (m["sender"]["name"], m["text"], [x["state"] for x in m["mentions"]])
        for m in machine.hub.state(None, None, "")["room"]
    ]


def test_the_agent_and_a_second_agent_talk_in_a_room(machine: Machine) -> None:
    machine.act("room", {"text": "I read this later.", "as": "agent"})
    assert machine.ids() == []
    machine.act("room", {"text": "Is it warm?", "as": "agent", "mention": True})
    (item,) = machine.json("read")["items"]
    assert (item["kind"], item["cause"]) == ("room", "room")
    assert item["data"] == {
        "room": {"id": ROOM, "name": "Playground room"},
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
        ("Playground", "Yes.", ["waiting"]),
    ]
    # The second agent answers with no mention, so the talk ends.
    machine.act("room", {"text": "Good.", "as": "agent"})
    assert shown(machine)[2][2] == ["done"]
    assert machine.ids() == []


def test_a_person_writes_in_the_room(machine: Machine) -> None:
    machine.act("room", {"text": "Is it warm?", "as": "person", "mention": True})
    assert machine.hub.state(None, None, "")["busy"]
    (item,) = machine.json("read")["items"]
    assert item["data"]["sender"]["kind"] == "person"


def test_the_history_has_pages(machine: Machine) -> None:
    for number in range(5):
        machine.act("room", {"text": str(number)})
    page = room(machine, "read", ROOM, "--limit", "2")
    assert [m["text"] for m in page["messages"]] == ["3", "4"]
    assert (page["before"], page["after"]) == (4, None)
    page = room(machine, "read", ROOM, "--limit", "2", "--before", "4")
    assert ([m["id"] for m in page["messages"]], page["after"]) == ([2, 3], 3)
    page = room(machine, "read", ROOM, "--after", "4")
    assert ([m["id"] for m in page["messages"]], page["before"]) == ([5], 5)
    (found,) = room(machine, "list")["rooms"]
    assert found == room(machine, "get", ROOM)
    assert [m["agent_id"] for m in found["members"]] == ["playground", "second"]


def test_a_refused_mention_keeps_the_message(machine: Machine) -> None:
    words = ("--mention", "playground", "--mention=none", "--mention", "second")
    posted = room(machine, "post", ROOM, "Hi", *words)
    assert {m["agent_id"]: m["code"] for m in posted["mentions"]} == {
        "second": None,
        "playground": "peer_self",
        "none": "not_member",
    }
    assert shown(machine) == [("Playground", "Hi", ["waiting"])]
    assert machine.ids() == []


def test_the_errors_of_a_room_have_the_exit_codes_of_hagent(machine: Machine) -> None:
    cases = {
        ("get",): 2,
        ("get", ".."): 2,
        ("get", "room-2"): 5,
        ("read", "room-2"): 5,
        ("read", ROOM, "--limit", "0"): 4,
        ("read", ROOM, "--before", "1", "--after", "1"): 4,
        ("post", ROOM): 2,
        ("post", "room-2", "Hi"): 5,
        ("post", ROOM, " "): 4,
        ("post", ROOM, "x" * 8001): 4,
        ("post", ROOM, "Hi", "--key", "k"): 2,
    }
    for words, code in cases.items():
        done = machine.cli("room", *words)
        assert (done.returncode, done.stdout) == (code, ""), words
    assert shown(machine) == []


def test_a_stop_keeps_the_room_and_a_new_chat_empties_it(machine: Machine) -> None:
    machine.act("room", {"text": "Hi", "mention": True})
    machine.act("stop", {})
    assert machine.cli("room", "post", ROOM, "late").returncode == 10
    machine.started()
    assert shown(machine) == [("Developer", "Hi", ["done"])]
    assert machine.ids() == []
    machine.act("reset", {})
    machine.started()
    assert shown(machine) == []
    assert room(machine, "read", ROOM)["messages"] == []
    # The earlier chat keeps its room.
    assert len(machine.hub.state(0, None, "")["room"]) == 1
