"""TASK-257: hagent-cli against the real channel code of the app.

`mise run check-cli` builds the program and gives its path in ``HAGENT_CLI``.
With no such variable the tests skip, because the app tests need no Rust.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.common.people import Person
from hagent_app.machine import ha_routes
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.radio_routes import RadioChannel
from hagent_app.machine.radio_stream import RadioStreams, StreamLimits
from hagent_app.radio import RadioBatch, RadioConfig
from hagent_app.radio.store import RadioStore
from hagent_app.tools.audit import AuditLog
from helpers.agents import definition
from helpers.fake_incus import short_dir
from helpers.fake_providers import fixture
from helpers.home import DEV_KITCHEN
from helpers.wait import WAIT_SECONDS, wait_until
from test_machine_a2a import Port, _pair
from test_machine_a2a import a2a_port as a2a_port  # noqa: PLC0414 - the fixture
from test_machine_chat import Env as ChatEnv
from test_machine_chat import _chat
from test_machine_chat import env as chat_env  # noqa: F401 - the fixture
from test_machine_chat import env as env  # noqa: PLC0414 - for the fixture `out`
from test_machine_ha import KITCHEN_IDS
from test_machine_ha import Env as HAEnv
from test_machine_ha import env as ha_env  # noqa: F401 - the fixture
from test_machine_models import AGENT, _chat_reply, _json
from test_machine_models import Env as ModelEnv
from test_machine_models import make_env as model_env  # noqa: F401 - the fixture
from test_machine_notes import start_notes
from test_machine_outputs import Env as OutputEnv
from test_machine_outputs import env as output_env  # noqa: F401 - the fixture
from test_machine_requests import Env as RequestEnv
from test_machine_requests import env as request_env  # noqa: F401 - the fixture
from test_outside_git import Git, commit, git
from test_outside_git import out as out  # noqa: PLC0414 - the fixture
from test_radio_stream import KITCHEN, PHONE, FakeFeed, store_record
from test_radio_stream import record as radio_record
from test_radio_tools import FakeStore, radio_env

CLI = os.environ.get("HAGENT_CLI", "")
pytestmark = pytest.mark.skipif(not CLI, reason="HAGENT_CLI names no program")
DOC = Path(__file__).resolve().parents[3] / "docs" / "hagent-cli.md"
# The nouns whose services run in the channel of ``chat_env``, and the others.
CHAT = (
    *("self", "inbox", "room", "message", "pin", "file", "request", "model", "agent"),
    *("person", "port", "repo", "version", "backup", "api", "input", "shutdown"),
    "header",
)
ELSEWHERE = ("proposal", "ha", "output", "radio", "automation", "config-file")
MakeModelEnv = Callable[..., Awaitable[ModelEnv]]


@dataclass
class Done:
    code: int
    out: str
    err: str
    is_json: bool = False

    @property
    def json(self) -> Any:
        assert self.code == 0, self.err
        return json.loads(self.out)


async def cli(sock: Path, *args: str, stdin: str = "") -> Done:
    process = await asyncio.create_subprocess_exec(
        CLI,
        *args,
        env={"HAGENT_SOCKET": str(sock), "HTTP_PROXY": "http://127.0.0.1:1"},
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(WAIT_SECONDS):
            out, err = await process.communicate(stdin.encode())
    finally:
        if process.returncode is None:
            process.kill()
    return Done(process.returncode or 0, out.decode(), err.decode(), "--json" in args)


def refused(done: Done, code: str, exit_status: int) -> None:
    """The refusal is on stderr only, with its code and a next step. With
    ``--json`` it is one JSON object."""
    if done.is_json:
        error = json.loads(done.err)
        assert set(error) == {"code", "message", "retry_after", "next"}
        assert error["code"] == code
        assert error["message"]
        assert error["next"]
    else:
        assert done.err.startswith(f"error: {code}: "), (done.err, done.out)
        assert "\nnext: " in done.err
    assert (done.code, done.out) == (exit_status, "")


# --------------------------------------------------------------------- HA


async def test_home_assistant_reads_hold_the_scope(ha_env: HAEnv) -> None:  # noqa: F811
    sock = ha_env.sock
    states = (await cli(sock, "ha", "list-states", "--json")).json
    assert sorted(s["entity_id"] for s in states) == KITCHEN_IDS
    text = await cli(sock, "ha", "list-states")
    assert text.out.startswith("entity_id\t")
    assert "light.kitchen\t" in text.out
    one = (await cli(sock, "ha", "get-state", "light.kitchen", "--json")).json
    assert one["entity_id"] == "light.kitchen"
    refused(await cli(sock, "ha", "get-state", "lock.front_door"), "not_found", 5)
    assert (await cli(sock, "ha", "get-config", "--json")).json["version"]
    assert "light.turn_on" in (await cli(sock, "ha", "list-services")).out


async def test_the_directory_is_short_and_whole(ha_env: HAEnv) -> None:  # noqa: F811
    """TASK-289: the shell of an agent shows 16 KB of an output."""
    ha, sock = ha_env.h.ha, ha_env.sock
    for n in range(400):
        name = {"friendly_name": f"Long name of the sensor for the test, number {n}"}
        ha.set_state(f"sensor.long_name_of_the_sensor_{n}", "1", name)
    await wait_until(lambda: len(list(ha_env.h.states)) > 400)
    done = await cli(sock, "ha", "find-entities", "LONG sensor", "--limit", "200")
    assert done.code == 0, done.err
    head = ["entity_id", "name", "device", "area", "hidden", "readable", "note"]
    assert done.out.splitlines()[0].split("\t") == head
    assert len(done.out.encode()) < 16_000
    assert "\nnext_offset: " in done.out
    assert "\ntotal: 400\n" in done.out
    one = (await cli(sock, "ha", "get-entity", "light.lounge", "--json")).json
    assert (one["name"], one["readable"]) == ("lounge", False)
    refused(await cli(sock, "ha", "get-entity", "light.nothing"), "not_found", 5)
    assert DEV_KITCHEN in (await cli(sock, "ha", "find-devices")).out
    device = (await cli(sock, "ha", "get-device", DEV_KITCHEN, "--json")).json
    assert "light.kitchen" in device["entities"]
    assert (await cli(sock, "ha", "find-integrations")).code == 0


async def test_an_agent_changes_a_note(
    ha_env: HAEnv,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TASK-291: read the note, change it, meet a change of a person, delete it."""
    notes = await start_notes(ha_env, monkeypatch)
    sock, home = notes.env.sock, notes.ha

    async def seen() -> str:
        done = await cli(sock, "ha", "get-entity", "light.lounge", "--json")
        return str(done.json["note_version"])

    first = ("ha", "set-note", "light.lounge", "On the table", "--seen", await seen())
    denied = await cli(sock, *first)
    refused(denied, "scope_denied", 6)
    assert "request create-notes" in denied.err
    assert notes.writes == []
    await notes.allow()
    done = await cli(sock, *first)
    assert (done.code, home.entities["light.lounge"]) == (0, "On the table"), done.err
    # A person changes it. The old version is then refused with the new text.
    old = await seen()
    await home.write("light.lounge", "In the hall")
    drop = ("ha", "delete-note", "light.lounge", "--seen")
    late = await cli(sock, *drop, old)
    assert (late.code != 0, "In the hall" in late.err) == (True, True), late.err
    assert home.entities["light.lounge"] == "In the hall"
    done = await cli(sock, *drop, await seen())
    assert (done.code, home.entities) == (0, {}), done.err


async def test_an_out_of_scope_call_never_reaches_ha(ha_env: HAEnv) -> None:  # noqa: F811
    sock = ha_env.sock
    outside = ["--entity", "light.kitchen_spot"]
    done = await cli(sock, "ha", "call-service", "light.turn_on", *outside)
    refused(done, "scope_denied", 6)
    command = {
        "type": "call_service",
        "domain": "light",
        "service": "turn_on",
        "target": {"entity_id": "light.kitchen_spot"},
    }
    done = await cli(sock, "ha", "send-commands", "-", stdin=json.dumps(command))
    assert done.code == 6, done.err
    assert done.err.startswith("error: unauthorized: ")
    assert json.loads(done.out)["success"] is False
    raw = await cli(
        sock,
        "api",
        "POST",
        "/ha/api/services/light/turn_on",
        "--body",
        '{"entity_id": "light.kitchen_spot"}',
    )
    refused(raw, "scope_denied", 6)
    stats = ["ha", "get-statistics", "--since", "2d", "--entity", "sensor.outside"]
    refused(await cli(sock, *stats), "unauthorized", 6)
    assert ha_env.h.ha.commands_of("call_service") == []
    assert ha_env.h.ha.commands_of("recorder/statistics_during_period") == []


async def test_a_service_call_in_the_scope_runs(ha_env: HAEnv) -> None:  # noqa: F811
    line = ["ha", "call-service", "light.turn_on", "--entity", "light.kitchen"]
    done = await cli(ha_env.sock, *line, "--body", '{"brightness": 3}')
    assert done.code == 0, done.err
    (call,) = ha_env.h.ha.commands_of("call_service")
    assert call["service_data"]["brightness"] == 3
    assert call["target"]["entity_id"] in ("light.kitchen", ["light.kitchen"])


async def test_the_filters_of_the_history_and_the_logbook(ha_env: HAEnv) -> None:  # noqa: F811
    """The channel ignores an unknown query key, so an exit status proves
    nothing: HA must get the filter."""
    ha = ha_env.h.ha
    ha.handlers["logbook/get_events"] = lambda _ha, _msg: []
    one = ["--entity", "light.kitchen", "--since", "2h", "--until", "1h"]
    done = await cli(ha_env.sock, "ha", "get-logbook", *one)
    assert (done.code, done.out) == (0, "(none)\n"), done.err
    flags = ["--all-changes", "--minimal", "--no-attributes"]
    assert (await cli(ha_env.sock, "ha", "get-history", *one, *flags)).code == 0
    logbook = ha.commands_of("logbook/get_events")
    history = ha.commands_of("history/history_during_period")
    assert logbook
    assert history
    assert all(c["entity_ids"] == ["light.kitchen"] for c in logbook + history)
    assert all(c["significant_changes_only"] is False for c in history)
    assert all(c["minimal_response"] and c["no_attributes"] for c in history)
    ha.commands.clear()
    assert (await cli(ha_env.sock, "ha", "get-history", *one)).code == 0
    (first, *_) = ha.commands_of("history/history_during_period")
    assert first["significant_changes_only"] is True


async def test_websocket_commands_and_a_subscription(ha_env: HAEnv) -> None:  # noqa: F811
    done = await cli(ha_env.sock, "ha", "send-commands", '{"type": "get_states"}')
    assert done.code == 0, done.err
    found = json.loads(done.out)
    assert (found["id"], found["success"]) == (1, True)
    line = '{"type": "subscribe_entities"}'
    done = await cli(ha_env.sock, "ha", "send-commands", line, "--limit", "1")
    assert done.code == 0, done.err
    first = json.loads(done.out.splitlines()[-1])
    assert set(first["event"]["a"]) == set(KITCHEN_IDS)
    done = await cli(ha_env.sock, "ha", "send-commands", '{"type": "no/such"}')
    assert (done.code, done.err.split(":")[1].strip()) == (4, "unknown_command")


# ------------------------------------------------- messages, inbox, agents


async def test_message_stream_reads_the_whole_producer_output(
    chat_env: ChatEnv,  # noqa: F811
) -> None:
    agent = await chat_env.machine_agent()
    chat_env.machine.people = lambda: [Person("ann", "Ann")]
    sock = chat_env.sock(agent.id)
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb") as pipe_in, os.fdopen(writer, "wb") as pipe_out:
        process = await asyncio.create_subprocess_exec(
            CLI,
            "message",
            "stream",
            "--title",
            "Build",
            "--pin",
            "--notify",
            "normal",
            "--body",
            '{"to": ["ann"]}',
            env={"HAGENT_SOCKET": str(sock)},
            stdin=pipe_in,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        producer = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import sys, time\n"
            "for text, size in [('λ', 40000), ('x', 40000), ('y', 80000)]:\n"
            "    sys.stdout.buffer.write(text.encode() * size)\n"
            "    sys.stdout.buffer.flush()\n"
            "    time.sleep(1.2)\n"
            "sys.exit(17)",
            stdout=pipe_out,
            stderr=asyncio.subprocess.PIPE,
        )
    try:
        async with asyncio.timeout(WAIT_SECONDS):
            (_, err), (_, producer_err) = await asyncio.gather(
                process.communicate(), producer.communicate()
            )
    finally:
        for child in (process, producer):
            if child.returncode is None:
                child.kill()
                await child.wait()
    assert producer.returncode == 17, producer_err.decode()
    assert process.returncode == 4 and err.startswith(b"error: too_large: ")
    (message,) = (await cli(sock, "message", "list", "--json")).json["messages"]
    assert (message["state"], message["title"]) == ("final", "Build")
    assert message["pin"]["open"] is True
    assert message["notice"] != "none"
    assert message["to"] == [{"id": "ann", "name": "Ann"}]
    assert message["text"] == "λ" * 40000 + "x" * 24000


async def test_messages_and_the_inbox(chat_env: ChatEnv) -> None:  # noqa: F811
    agent = await chat_env.machine_agent()
    sock = chat_env.sock(agent.id)
    posted = (
        await cli(sock, "message", "post", "-", "--json", stdin="# Hi\n\nall")
    ).json
    assert (await cli(sock, "message", "get", posted["id"])).code == 0
    streamed = await cli(sock, "message", "stream", "--json", stdin="A text")
    assert streamed.json["state"] == "final"
    asked = await cli(
        sock,
        *("message", "ask", "Now?", "--title", "Q", "--json"),
        *("--choice", "yes=Yes", "--choice", "Later"),
    )
    for delay, code in (("1m", 0), ("45s", 2), ("30d", 0), ("31d", 4)):
        line = ["message", "ask", "Now?", "--title", "Q", "--expires-at", delay]
        done = await cli(sock, *line, "--choice", "Yes", "--choice", "No")
        assert done.code == code, (delay, done.err)
    listed = (await cli(sock, "message", "list", "--json")).json
    ids = {m["id"] for m in listed["messages"]}
    assert {posted["id"], streamed.json["id"], asked.json["id"]} <= ids
    # A pin needs a title: the channel says so, not the program.
    refused(await cli(sock, "message", "post", "x", "--pin"), "bad_request", 4)
    await chat_env.submit(_chat(agent.id, "hello"))
    (item,) = (await cli(sock, "inbox", "read", "--wait", "20", "--json")).json["items"]
    assert item["data"]["text"] == "hello"
    line = ["message", "post", "Hi", "--reply-to", item["id"]]
    assert (await cli(sock, *line)).code == 0
    done = await cli(sock, "inbox", "ack", item["id"], "--json")
    assert done.json["acked"] == [item["id"]]
    done = await cli(sock, "inbox", "ack", "inbox-999999")
    assert (done.code, done.err.split(":")[1]) == (5, " not_found")
    facts = await cli(sock, "self", "get")
    assert facts.code == 0, facts.err
    assert "routes" not in facts.out


async def test_the_text_output_names_the_person(chat_env: ChatEnv) -> None:  # noqa: F811
    """TASK-267.2: each message and each item has the name of its person."""
    agent = await chat_env.machine_agent()
    sock = chat_env.sock(agent.id)
    person = Person("a" * 32, "Ann Example")
    await chat_env.chat.send(agent.id, "Hi", person=person)
    await chat_env.chat.send(agent.id, "No login", person=None)
    read = await cli(sock, "inbox", "read", "--wait", "25")
    assert read.out.count("user_name: ") == 1
    assert "user_name: Ann Example" in read.out
    listed = await cli(sock, "message", "list")
    header, *rows = [line.split("\t") for line in listed.out.splitlines()]
    at = header.index("user_name")
    assert [(r[at], r[-1]) for r in rows] == [("Ann Example", "Hi"), ("-", "No login")]


async def test_a_message_and_a_question_name_a_person(chat_env: ChatEnv) -> None:  # noqa: F811
    """TASK-267.5: the list of the people, and ``--to``."""
    agent = await chat_env.machine_agent()
    sock = chat_env.sock(agent.id)
    chat_env.machine.people = lambda: [Person("a1", "Ann"), Person("b2", "Bob")]
    listed = await cli(sock, "person", "list")
    assert listed.out.splitlines() == ["id\tname", "a1\tAnn", "b2\tBob"]
    line = ("message", "post", "Hi", "--title", "T", "--notify", "normal", "--json")
    posted = await cli(sock, *line, "--to", "a1", "--to", "b2")
    assert [p["name"] for p in posted.json["to"]] == ["Ann", "Bob"]
    ask = (
        "message",
        "ask",
        "Now?",
        "--title",
        "Q",
        "--choice",
        "Yes",
        "--choice",
        "No",
    )
    asked = await cli(sock, *ask, "--to", "b2", "--json")
    ann, bob = {"id": "a1", "name": "Ann"}, {"id": "b2", "name": "Bob"}
    assert asked.json["to"] == [bob]
    draft = (await cli(sock, "message", "draft", "Hi", "--json")).json["id"]
    finish = ("message", "finish", draft, "--title", "T", "--pin", "--json")
    refused(await cli(sock, *finish, "--to", "c3"), "person_not_found", 5)
    assert (await cli(sock, *finish, "--to", "a1")).json["to"] == [ann]
    done = await cli(sock, *line, "--to", "c3")
    refused(done, "person_not_found", 5)
    assert "hagent-cli person list" in done.err
    chat = (await cli(sock, "message", "list", "--json")).json["messages"]
    assert len(chat) == 3


async def test_a_service_reads_its_inbox_and_adds_to_default(
    chat_env: ChatEnv,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent, other = await chat_env.machine_agent(), await chat_env.machine_agent()
    sock = chat_env.sock(agent.id)
    add = ("inbox", "add", "tank", "-", "--inbox", "sensors", "--json")
    data = ("--data", '{"level": 8}')
    added = (await cli(sock, *add, *data, stdin="# Low\n\n8 %")).json
    assert (added["inbox"], added["created"]) == ("sensors", True)
    assert (await cli(sock, "inbox", "read", "--json")).json["items"] == []
    line = ("inbox", "read", "--inbox", "sensors", "--json")
    assert (await cli(chat_env.sock(other.id), *line)).json["items"] == []
    (item,) = (await cli(sock, *line, "--wait", "20")).json["items"]
    assert item["id"] == added["id"]
    assert item["data"]["text"] == "# Low\n\n8 %"
    assert item["data"]["data"] == {"level": 8}
    # The service wakes the model one time, also when it repeats the add.
    wake = ("inbox", "add", "judge", "Look at the tank", "--key", item["id"])
    first = (await cli(sock, *wake, "--json")).json
    assert (await cli(sock, "inbox", "ack", item["id"])).code == 0
    again = (await cli(sock, *wake, "--json")).json
    assert (again["id"], again["created"]) == (first["id"], False)
    (item,) = (await cli(sock, "inbox", "read", "--json")).json["items"]
    assert (item["id"], item["inbox"]) == (first["id"], "default")
    merge = ("inbox", "add", "level", "--merge", "--json")
    assert [(await cli(sock, *merge)).json["merged"] for _ in range(2)] == [False, True]
    # The refusals: a bad name, two flags, a full inbox and the rate.
    refused(await cli(sock, "inbox", "read", "--inbox", "A b"), "bad_request", 4)
    refused(await cli(sock, *wake, "--merge"), "bad_request", 4)
    monkeypatch.setattr(inbox_rows, "MAX_WAITING_ITEMS", 2)
    refused(await cli(sock, "inbox", "add", "x"), "inbox_full", 9)
    monkeypatch.setattr(inbox_rows, "MAX_ADDS", 1)
    refused(await cli(sock, "inbox", "add", "x"), "rate_limited", 8)


async def test_a_question_and_a_request_name_the_inbox(
    chat_env: ChatEnv,  # noqa: F811
) -> None:
    """TASK-266.2: each command that causes a later item takes ``--inbox``."""
    agent = await chat_env.machine_agent()
    sock = chat_env.sock(agent.id)
    box = ("--inbox", "sensors", "--json")
    choices = ("--title", "Vent", "--choice", "Yes", "--choice", "No")
    asked = (await cli(sock, "message", "ask", "Open it?", *choices, *box)).json
    assert asked["question"]["inbox"] == "sensors"
    draft = (await cli(sock, "message", "draft", "Open", "--json")).json
    done = await cli(sock, "message", "finish", draft["id"], *choices, *box)
    assert done.json["question"]["inbox"] == "sensors"
    want = ("--reason", "For the night.", "--read", "light.hall")
    made = (await cli(sock, "request", "create", *want, *box)).json
    assert made["inbox"] == "sensors"
    hosts = ("--host", "a.example:443", "--host", "*.b.example:443")
    made = (await cli(sock, "request", "create-egress", *want[:2], *hosts, *box)).json
    assert (made["inbox"], made["egress"]) == (
        "sensors",
        ["*.b.example:443", "a.example:443"],
    )
    made = (await cli(sock, "request", "create-radio", *want[:2], *box)).json
    assert (made["inbox"], made["radio"]) == ("sensors", True)
    made = (await cli(sock, "request", "create-notes", *want[:2], *box)).json
    assert (made["inbox"], made["notes"]) == ("sensors", True)


async def test_an_agent_is_ready_for_a_planned_stop(
    chat_env: ChatEnv,  # noqa: F811
) -> None:
    agent = await chat_env.machine_agent()
    sock = chat_env.sock(agent.id)
    await chat_env.maintenance.plan({"reason": "A new version"})
    (item,) = (await cli(sock, "inbox", "read", "--json")).json["items"]
    assert (item["kind"], item["data"]["event"]) == ("shutdown", "planned")
    found = (await cli(sock, "shutdown", "get", "--json")).json
    assert (found["state"], found["reason"]) == ("planned", "A new version")
    named = ("shutdown", "ready", "--shutdown", item["data"]["shutdown_id"])
    # The note is optional.
    assert (await cli(sock, *named, "--json")).json["note"] is None
    done = (await cli(sock, *named, "All is safe", "--json")).json
    assert done["note"] == "All is safe"
    assert done["ready_at"]
    # An answer never counts for the next round: not with the ID of the last one, and
    # not with no ID.
    await chat_env.maintenance.cancel()
    late = await cli(sock, *named, "Safe")
    assert (late.code, "conflict" in late.err) == (9, True)
    await chat_env.maintenance.plan({})
    late = await cli(sock, *named, "Safe")
    assert (late.code, "conflict" in late.err) == (9, True)
    bare = await cli(sock, "shutdown", "ready", "Safe")
    assert (bare.code, "--shutdown" in bare.err) == (2, True)
    assert (await cli(sock, "shutdown", "get", "--json")).json["ready_at"] is None


async def test_an_agent_hears_a_room_and_reacts(chat_env: ChatEnv) -> None:  # noqa: F811
    agent = await chat_env.machine_agent()
    sock = chat_env.sock(agent.id)
    room = (await cli(sock, "room", "create", "Plan", "--json")).json["id"]
    for word, hears in (("on", True), ("off", False)):
        done = await cli(sock, "room", "hearing", word, "--json")
        assert done.json == {"hears": hears}
        (one,) = (await cli(sock, "room", "get", room, "--json")).json["members"]
        assert one["can_hear"] is hears
    assert (await cli(sock, "room", "hearing", "true")).code == 2
    number = (await cli(sock, "room", "post", room, "Hello", "--json")).json["id"]
    message, missing = str(number), str(number + 1)
    found = (await cli(sock, "room", "react", room, message, "👍", "--json")).json
    assert [r["emoji"] for r in found["reactions"]] == ["👍"]
    found = (await cli(sock, "room", "unreact", room, message, "👍", "--json")).json
    assert found["reactions"] == []
    refused(await cli(sock, "room", "react", room, missing, "👍"), "not_found", 5)
    refused(await cli(sock, "room", "react", room, message, "ok"), "bad_request", 4)


async def test_an_agent_call_and_its_refusal(
    chat_env: ChatEnv,  # noqa: F811
    a2a_port: Port,
) -> None:
    sender, receiver = await _pair(chat_env, port=a2a_port.port)
    sock = chat_env.sock(sender.id)
    done = await cli(sock, "agent", "send", receiver.id, "Hello", "--json")
    assert done.json["task"]["id"] == "t1"
    sent = next(r for r in a2a_port.requests if r[1] == "/message:send")
    assert sent[2]["message"]["parts"] == [{"text": "Hello"}]
    assert sent[3]["A2A-Version"] == "1.0"
    done = await cli(sock, "agent", "stream", receiver.id, "Hello", "--json")
    assert done.code == 0, done.err
    states = [json.loads(e)["data"]["statusUpdate"] for e in done.out.splitlines()]
    assert states[-1]["status"]["state"] == "TASK_STATE_COMPLETED"
    done = await cli(chat_env.sock(receiver.id), "agent", "send", sender.id, "Back")
    refused(done, "peer_not_allowed", 6)


async def test_a_call_to_the_port_of_a_peer(
    chat_env: ChatEnv,  # noqa: F811
    a2a_port: Port,
    tmp_path: Path,
) -> None:
    """TASK-268.4: the list, a call, an error of the peer and a refusal."""
    sender, receiver = await _pair(chat_env, port=a2a_port.port)
    sock, theirs = chat_env.sock(sender.id), chat_env.sock(receiver.id)
    line = ("port", "set", "data", "--port", str(a2a_port.port), "--mode", "api")
    call = ("agent", "call", receiver.id, "data")
    assert (await cli(theirs, *line)).code == 0
    refused(await cli(sock, *call, "GET", "/tasks/t1"), "port_closed", 6)
    assert (await cli(theirs, *line, "--peers", "true")).code == 0
    listed = await cli(sock, "agent", "list-ports")
    assert listed.out.splitlines()[1].startswith(f"{receiver.id}\tReceiver\tdata\t/")
    before = len(a2a_port.requests)
    body = tmp_path / "body.json"
    body.write_text(json.dumps({"message": {"parts": [{"text": "Hello"}]}}))
    target, out = "/message:send", tmp_path / "out"
    save = ("--body-file", str(body), "--output", str(out))
    done = await cli(sock, *call, "POST", target, *save)
    assert done.code == 0, done.err
    assert json.loads(out.read_text())["task"]["id"] == "t1"
    assert a2a_port.requests[before][3]["Hagent-Sender"] == sender.id
    done = await cli(sock, *call, "GET", "/nothing")
    assert (done.code, done.err.split(":")[1]) == (11, " peer_error"), done.err
    refused(await cli(sock, *call, "GET", "/%2e%2e/x"), "bad_request", 4)
    refused(
        await cli(theirs, "agent", "call", sender.id, "data", "GET", "/"),
        "peer_not_allowed",
        6,
    )


def _examples(*nouns: str) -> list[list[str]]:
    """The words of the examples of ``nouns`` in the reference."""
    lines = re.findall(r"^```sh\nhagent-cli (.*)$", DOC.read_text(), re.MULTILINE)
    # Each noun has its examples in one of the tests below.
    assert {line.split()[0] for line in lines} == {*CHAT, *ELSEWHERE}
    return [shlex.split(line) for line in lines if line.split()[0] in nouns]


async def _run_examples(sock: Path, folder: Path, *nouns: str) -> dict[str, Done]:
    """Run the examples and check that the channel accepts their form: a
    target of an example can be absent or not allowed."""
    plot = folder / "plot.png"
    plot.write_bytes(b"\x89PNG\r\n\x1a\n")
    limit = asyncio.Semaphore(4)

    async def run(words: list[str]) -> tuple[str, Done]:
        line = list(words)
        for index, word in enumerate(words):
            if word.startswith(("/srv/jobs/", "/tmp/")):  # noqa: S108 - an example
                line[index] = str(folder / Path(word).name)
            elif words[index - 1] in ("--for", "--wait"):
                line[index] = "1"
        async with limit:
            return shlex.join(words), await cli(sock, *line)

    done = dict(await asyncio.gather(*(run(w) for w in _examples(*nouns))))
    assert done
    bad = {k: d.err for k, d in done.items() if d.code in (1, 2, 3, 4)}
    assert bad == {}
    return done


async def test_the_channel_accepts_the_form_of_the_examples(
    chat_env: ChatEnv,  # noqa: F811
    tmp_path: Path,
) -> None:
    agent = await chat_env.machine_agent()
    sock = chat_env.sock(agent.id)
    # The link of an example needs its port.
    port = ("port", "set", "graph", "--port", "8080", "--mode", "ui")
    assert (await cli(sock, *port)).code == 0
    done = await _run_examples(sock, tmp_path, *CHAT)
    assert done["header list-links"].code == 0
    assert sum(d.code == 0 for d in done.values()) > 15
    # The example ``repo set climate`` makes the repository of the other examples.
    absent = await cli(sock, "repo", "sync", "absent")
    hint = absent.err.splitlines()[1]
    assert hint == "next: to see what exists: hagent-cli repo list"


async def test_the_channel_accepts_the_ha_examples(
    ha_env: HAEnv,  # noqa: F811
    tmp_path: Path,
) -> None:
    done = await _run_examples(ha_env.sock, tmp_path, "ha")
    assert done["ha list-states"].code == 0


async def test_the_channel_accepts_the_automation_examples(
    request_env: RequestEnv,  # noqa: F811
    tmp_path: Path,
) -> None:
    """With no such automation, and with the rights of an administrator."""
    agent = await request_env.agent({"admin": True})
    sock = request_env.root / "channels" / f"hagent-{agent.id}" / "hagent.sock"
    done = await _run_examples(sock, tmp_path, "automation")
    assert len(done) == 7
    assert done["automation list"].code == 0
    refused(done["automation turn-on automation.night"], "not_found", 5)


async def test_the_config_file_commands(
    request_env: RequestEnv,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Read a file, change the copy and propose it."""
    agent = await request_env.agent(tools__config_files=True)
    sock = request_env.root / "channels" / f"hagent-{agent.id}" / "hagent.sock"
    listed = await cli(sock, "config-file", "list")
    assert listed.code == 0
    assert "packages/heat.yaml" in listed.out
    path, copy = "packages/heat.yaml", tmp_path / "heat.yaml"
    got = await cli(sock, "config-file", "get", path, "--output", str(copy), "--json")
    assert got.code == 0, got.err
    assert copy.read_text() == request_env.files.files[path]
    copy.write_text(copy.read_text() + "    icon: mdi:fire\n")
    line = ("config-file", "propose", "--reason", "r", "--file", f"{path}={copy}")
    # A forgotten digest never overwrites a file.
    refused(await cli(sock, *line), "conflict", 9)
    base = f"{path}={got.json['digest']}"
    done = await cli(sock, *line, "--base", base, "--json")
    assert done.code == 0, done.err
    assert (done.json["kind"], done.json["state"]) == ("file_change", "open")
    assert request_env.files.ops("write") == []
    refused(await cli(sock, "config-file", "get", "secrets.yaml"), "scope_denied", 6)


async def test_the_channel_accepts_the_output_examples(
    output_env: OutputEnv,  # noqa: F811
    tmp_path: Path,
) -> None:
    agent = await output_env.agent()
    sock = output_env.folder / f"{agent.id}.sock"
    done = await cli(
        sock,
        *shlex.split(
            "output set tank_level --name Tank --platform sensor --unit % "
            "--state-class measurement"
        ),
    )
    assert done.code == 0, done.err
    assert (await cli(sock, "output", "set-value", "tank_level", "73.50")).code == 0
    listed = (await cli(sock, "output", "list", "--json")).json
    assert [o["value"] for o in listed["outputs"]] == [73.5]
    assert "- key: tank_level\n" in (await cli(sock, "output", "list")).out
    await _run_examples(sock, tmp_path, "output")


@pytest.mark.parametrize(
    ("spec", "value", "sent"),
    [
        ("--platform button --icon mdi:snowflake", None, None),
        ("--platform select --option eco --option boost", "boost", "boost"),
        ("--platform number --min 5 --max 25 --step 0.5 --unit °C", "21.5", 21.5),
        ("--platform text --max 40", "42", "42"),
        ("--platform switch --initial false", "true", True),
    ],
    ids=["button", "select", "number", "text", "switch"],
)
async def test_an_agent_runs_an_input_of_each_kind(
    chat_env: ChatEnv,  # noqa: F811
    spec: str,
    value: str | None,
    sent: Any,
) -> None:
    """TASK-271: make, change, read, set and remove an input."""
    agent = await chat_env.machine_agent()
    sock = chat_env.sock(agent.id)
    line = ("input", "set", "it", "--inbox", "people", *shlex.split(spec), "--json")
    assert (await cli(sock, *line, "--name", "First")).code == 0
    made = (await cli(sock, *line, "--name", "Second")).json
    assert (made["name"], made["inbox"]) == ("Second", "people")
    if value is None:
        refused(await cli(sock, "input", "set-value", "it", "1"), "bad_request", 4)
    else:
        flags = ("--as-text",) if sent == "42" else ()
        done = await cli(sock, "input", "set-value", "it", value, *flags, "--json")
        assert (done.json["changed"], done.json["value"]) == (True, sent)
    await chat_env.inputs.change(
        agent.id,
        "it",
        {"boost": "eco", 21.5: 22, "42": "Hi", True: False}.get(sent),
        user_id="ann",
        user_name="Ann",
        context_id=None,
    )
    read = ("inbox", "read", "--inbox", "people", "--wait", "20", "--json")
    (item,) = (await cli(sock, *read)).json["items"]
    listed = (await cli(sock, "input", "list", "--json")).json["inputs"]
    assert [i["value"] for i in listed] == [item["data"]["data"]["value"]]
    assert item["data"]["data"]["user_name"] == "Ann"
    assert (await cli(sock, "input", "remove", "it")).code == 0
    refused(await cli(sock, "input", "remove", "it"), "not_found", 5)


async def _made(sock: Path, noun: str, spec: str) -> None:
    """Make ``it`` on the managed device ``box`` and change its name."""
    box = await cli(sock, "output", "set-device", "box", "--name", "Box")
    assert box.code == 0
    line = ("set", "it", "--device", "box", *shlex.split(spec))
    for name in ("First", "Second"):
        done = await cli(sock, noun, *line, "--name", name, "--json")
        assert done.code == 0, done.err
        assert (done.json["name"], done.json["device"]) == (name, "box")


async def _removed(sock: Path, noun: str, value: Any) -> None:
    """``it`` has ``value`` in the list. Then it goes."""
    listed = (await cli(sock, noun, "list", "--json")).json[f"{noun}s"]
    assert [i["value"] for i in listed] == [value]
    assert (await cli(sock, noun, "remove", "it")).code == 0
    assert (await cli(sock, noun, "list", "--json")).json[f"{noun}s"] == []


CLIMATE = "--hvac-mode off --hvac-mode heat --min-temp 5 --max-temp 25 --unit °C"
LIGHT = (
    "--color-mode hs --color-mode color_temp --min-kelvin 2200 --max-kelvin 6000"
    " --effect off --effect candle --transition --flash"
)


@pytest.mark.parametrize(
    ("spec", "value", "part"),
    [
        ("date", "2026-02-01", "2026-02-01"),
        ("time", "07:30:00", "07:30:00"),
        ("datetime", "2026-02-01T07:30:00Z", "2026-02-01T07:30:00+00:00"),
        (f"climate {CLIMATE}", '{"hvac_mode": "heat"}', {"hvac_mode": "heat"}),
        ("fan --speed-count 4", '{"percentage": 50}', {"on": True, "percentage": 50}),
        (f"light {LIGHT}", '{"hs_color": [30, 80]}', {"on": True, "color_mode": "hs"}),
    ],
    ids=["date", "time", "datetime", "climate", "fan", "light"],
)
async def test_an_agent_runs_each_new_kind_of_input(
    chat_env: ChatEnv,  # noqa: F811
    spec: str,
    value: str,
    part: Any,
) -> None:
    """TASK-272: make, change, set, read and remove, on a managed device."""
    agent = await chat_env.machine_agent()
    sock = chat_env.sock(agent.id)
    await _made(sock, "input", f"--platform {spec}")
    done = await cli(sock, "input", "set-value", "it", value, "--json")
    assert done.code == 0, done.err
    full = done.json["value"]
    if isinstance(part, dict):
        assert {k: full[k] for k in part} == part
    else:
        assert full == part
    await _removed(sock, "input", full)


async def test_an_agent_runs_a_todo_list(chat_env: ChatEnv) -> None:  # noqa: F811
    agent = await chat_env.machine_agent()
    sock = chat_env.sock(agent.id)
    await _made(sock, "input", "--platform todo --feature create")
    line = ("add-item", "it", "Clean", "--due", "2026-02-01", "--json")
    item = (await cli(sock, "input", *line)).json["item"]
    line = ("change-item", "it", item["uid"], "--status", "completed", "--json")
    done = (await cli(sock, "input", *line)).json
    assert (done["item"]["status"], done["item"]["due"]) == ("completed", "2026-02-01")
    # The full list needs the time of the last read.
    write = ("input", "set-value", "it", '[{"summary": "New"}]')
    refused(await cli(sock, *write), "bad_request", 4)
    refused(await cli(sock, *write, "--expected-value-at", "old"), "conflict", 9)
    at = done["value_at"]
    new = await cli(sock, *write, "--expected-value-at", at, "--json")
    (item,) = new.json["value"]
    assert (await cli(sock, "input", "remove-item", "it", item["uid"])).code == 0
    await _removed(sock, "input", [])


@pytest.mark.parametrize(
    ("spec", "value", "sent"),
    [
        ("fan --oscillate", '{"on": true}', {"on": True, "oscillating": None}),
        ("todo", "[]", []),
        (
            "device_tracker --source-type router",
            '{"in_zones": ["zone.home"]}',
            {"in_zones": ["zone.home"]},
        ),
        ("sensor --device-class date", "2026-02-01", "2026-02-01"),
        ("event --event-type ring --device-class doorbell", "ring", "ring"),
    ],
    ids=["fan", "todo", "device_tracker", "date", "event"],
)
async def test_an_agent_runs_each_new_kind_of_output(
    chat_env: ChatEnv,  # noqa: F811
    spec: str,
    value: str,
    sent: Any,
) -> None:
    agent = await chat_env.machine_agent()
    sock = chat_env.sock(agent.id)
    outputs = chat_env.machine.outputs
    assert outputs is not None
    await _made(sock, "output", f"--platform {spec}")
    if spec.startswith("event"):
        # With no integration, the event does not fire.
        lost = await cli(sock, "output", "set-value", "it", value)
        refused(lost, "ha_unavailable", 10)

        async def send(*_args: Any) -> None:
            return

        outputs.send_event = send
    done = await cli(sock, "output", "set-value", "it", value, "--json")
    assert done.code == 0, done.err
    await _removed(sock, "output", sent)


async def test_an_agent_sets_an_image(
    chat_env: ChatEnv,  # noqa: F811
    tmp_path: Path,
) -> None:
    agent = await chat_env.machine_agent()
    sock = chat_env.sock(agent.id)
    await _made(sock, "output", "--platform image")
    plot = tmp_path / "plot.bin"
    plot.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(70_000))
    done = (await cli(sock, "output", "set-image", "it", str(plot), "--json")).json
    assert (done["changed"], done["value"]["content_type"]) == (True, "image/png")
    assert done["value"]["size"] == 70_008
    plot.write_bytes(b"<svg/>")
    refused(await cli(sock, "output", "set-image", "it", str(plot)), "bad_request", 4)
    await _removed(sock, "output", done["value"])


async def test_an_agent_takes_and_declines_a_proposal(
    out: Git,
    tmp_path: Path,
) -> None:
    """The commands of the message, with the real program and real git."""
    agent = await out.agent()
    clone = await (await out.program(agent)).clone(agent)
    source = out.source(agent)
    async with out.socket(agent) as sock:
        done = await _run_examples(sock, tmp_path, "proposal")
        assert done["proposal list --state all"].code == 0
        for branch in ("take", "refuse"):
            await commit(clone, f"{branch}.txt")
            await git(clone, "push", "-q", "origin", f"HEAD:{branch}")
        refuse, take = [r.id for r in await out.rows(agent)]
        listed = await cli(sock, "proposal", "list")
        assert take in listed.out
        assert refuse in listed.out
        file, ref = tmp_path / "take.bundle", f"refs/proposals/{take}"
        got = await cli(sock, "proposal", "bundle", take, "--output", str(file))
        assert got.code == 0, got.err
        await git(source, "fetch", "-q", str(file), f"+{ref}:{ref}")
        await git(source, "merge", "-q", "--no-ff", "-m", "Take it", ref)
        await out.mirror(agent)
        assert "merged" in (await cli(sock, "proposal", "get", take)).out
        no = await cli(sock, "proposal", "decline", refuse, "The tests fail")
        assert no.code == 0, no.err
        again = await cli(sock, "proposal", "decline", refuse, "x")
        assert again.code != 0
        assert "declined" in again.err
    assert {r.id: r.state for r in await out.rows(agent)} == {
        take: "merged",
        refuse: "declined",
    }


async def test_the_channel_accepts_the_radio_examples(tmp_path: Path) -> None:
    async with radio_env(tmp_path, FakeStore()) as env, short_dir() as folder:
        audit = AuditLog(env.db)
        streams = RadioStreams(
            lambda: cast("Any", FakeFeed()),
            env.agents.reader,
            lambda: audit,
            limits=StreamLimits(heartbeat=0.3),
        )
        services = ChannelServices(
            radio=RadioChannel(env.agents.reader, lambda: env.executor),
            radio_streams=streams,
        )

        async def facts(_agent_id: str) -> dict[str, Any] | None:
            return {}

        server = ChannelServer(facts, services)
        socks = {}
        for allowed in (True, False):
            data = definition(name=f"Radio {allowed}", tools__radio=allowed)
            agent = await env.agents.create(AgentDefinition.from_json(json.dumps(data)))
            socks[allowed] = folder / f"{allowed}.sock"
            await server.open(agent.id, socks[allowed], None)
        try:
            done = await _run_examples(socks[True], tmp_path, "radio")
            assert done["radio list-scanners"].code == 0
            calls = len(env.store.calls)
            done = await _run_examples(socks[False], tmp_path, "radio")
            assert {d.code for d in done.values()} == {6}
            assert len(env.store.calls) == calls
        finally:
            await streams.stop()
            await server.close_all()


class SeenStreams(RadioStreams):
    """The real streams. They tell when the program has the start of its answer."""

    has_answer = False

    async def _serve(self, *args: Any) -> str | None:
        # The headers of the answer went out before this call.
        self.has_answer = True
        return await super()._serve(*args)


@dataclass
class RadioLine:
    """The channel of one agent. A test cuts it and opens it again."""

    sock: Path
    feed: Any
    env: Any
    agent_id: str

    @asynccontextmanager
    async def open(self, limits: StreamLimits | None = None) -> AsyncIterator[None]:
        """Give control back when the program has the start of its answer."""

        async def facts(_agent_id: str) -> dict[str, Any] | None:
            return {}

        audit = AuditLog(self.env.db)
        streams = SeenStreams(
            lambda: self.feed, self.env.agents.reader, lambda: audit, limits
        )
        server = ChannelServer(facts, ChannelServices(radio_streams=streams))
        await server.open(self.agent_id, self.sock, None)
        try:
            await wait_until(lambda: streams.has_answer)
            yield
        finally:
            await streams.stop()
            await server.close_all()


@asynccontextmanager
async def radio_line(tmp_path: Path, feed: Any) -> AsyncIterator[RadioLine]:
    async with radio_env(tmp_path, FakeStore()) as env, short_dir() as folder:
        data = json.dumps(definition(name="Radio", tools__radio=True))
        agent = await env.agents.create(AgentDefinition.from_json(data))
        yield RadioLine(folder / "a.sock", feed, env, agent.id)


def follow(line: RadioLine, *more: str) -> asyncio.Task[Done]:
    """Start the program. It needs the channel only at its first request, so
    the caller opens the channel next, before the loop runs again."""

    async def run() -> Done:
        await wait_until(line.sock.exists)
        words = ("radio", "stream-records", "--reconnect", "--json", *more)
        return await cli(line.sock, *words)

    return asyncio.create_task(run())


async def record_ids(running: asyncio.Task[Done]) -> list[str]:
    """The IDs that the program printed. It printed nothing else."""
    done = await asyncio.wait_for(running, WAIT_SECONDS)
    assert (done.code, done.err) == (0, "")
    events = [json.loads(row) for row in done.out.splitlines()]
    assert {e["event"] for e in events} == {"record"}
    return [e["id"] for e in events]


async def test_a_radio_stream_goes_on_after_a_restart_of_the_channel(
    tmp_path: Path,
) -> None:
    """No record gets lost, also when none came before the cut."""
    feed = FakeFeed()

    def write() -> None:
        feed.commit([(KITCHEN, radio_record(PHONE, -60, time.time()))])

    async with radio_line(tmp_path, feed) as line:
        running = follow(line, "--limit", "4")
        async with line.open():
            pass
        write()
        for _ in range(2):
            async with line.open():
                write()
                await asyncio.sleep(0.3)
            write()
        assert await record_ids(running) == ["1", "2", "3", "4"]


async def test_a_quiet_radio_stream_repeats_no_old_record(tmp_path: Path) -> None:
    """The real store: an idle store has no mark near the start of the program."""
    store = RadioStore(RadioConfig(flush_seconds=0.05), tmp_path / "radio.sqlite")
    await store.open()

    async def write(at: float) -> None:
        flushed = asyncio.Event()
        unsubscribe = store.subscribe(lambda _batch: flushed.set())
        store.add(RadioBatch("bluetooth", [(KITCHEN, store_record(PHONE, at))]))
        async with asyncio.timeout(WAIT_SECONDS):
            await flushed.wait()
        unsubscribe()

    try:
        async with radio_line(tmp_path, store) as line:
            await write(time.time() - 1800)
            running = follow(line, "--limit", "1")
            async with line.open():
                pass
            # The advert is older than the program: the record is still new.
            await write(time.time() - 60)
            async with line.open():
                assert await record_ids(running) == ["2"]
    finally:
        await store.stop()


async def test_the_minimum_interval_holds_over_a_restart_of_the_channel(
    tmp_path: Path,
) -> None:
    feed = FakeFeed()
    async with radio_line(tmp_path, feed) as line:
        running = follow(line, "--min-interval", "60", "--limit", "2")
        async with line.open():
            feed.commit([(KITCHEN, radio_record(PHONE, -60, 0.0))])
            await asyncio.sleep(0.3)
        feed.commit([(KITCHEN, radio_record(PHONE, -60, 1.0))])
        async with line.open():
            feed.commit([(KITCHEN, radio_record(PHONE, -60, 60.0))])
            assert await record_ids(running) == ["1", "3"]


async def test_a_refused_websocket_names_the_seconds_to_wait(
    ha_env: HAEnv,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ha_routes, "MAX_WEBSOCKETS", 0)
    done = await cli(ha_env.sock, "ha", "send-commands", '{"type":"ping"}', "--json")
    refused(done, "rate_limited", 8)
    assert json.loads(done.err)["retry_after"] == 1


# ----------------------------------------------------------------- models


async def test_a_model_call_and_its_refusals(model_env: MakeModelEnv) -> None:  # noqa: F811
    env = await model_env()
    env.upstream.reply = lambda _r: _json(200, _chat_reply())
    line = ["model", "ask", "Which colour?", "--model"]
    done = await cli(env.sock, *line, "openai/gpt-4o-mini", "--max-tokens", "20")
    assert (done.code, done.out) == (0, "Blue.\n"), done.err
    assert env.upstream.body()["max_completion_tokens"] == 20
    count = len(env.upstream.seen)
    env.providers.component.meter.set_agent_budgets({AGENT: 0.0})
    refused(await cli(env.sock, *line, "openai/gpt-4o-mini"), "budget_spent", 7)
    for model in ("openai/none", "anthropic/none"):
        done = await cli(env.sock, *line, model)
        assert done.code in (4, 5, 6), done.err
        assert done.err.startswith("error: ")
        assert done.out == ""
    assert len(env.upstream.seen) == count


async def test_a_decision_and_its_refusals(model_env: MakeModelEnv) -> None:  # noqa: F811
    env = await model_env()
    recorded = fixture("decision-openai")
    env.upstream.reply = lambda _r: _json(200, recorded["response"])
    question = recorded["request"]["questions"][0]
    line = ["model", "decide", "17 degrees", "--question", json.dumps(question)]
    line.append("--model")
    done = await cli(env.sock, *line, "openai/gpt-6-luna", "--json")
    assert done.code == 0, done.err
    assert json.loads(done.out) == recorded["response"]
    assert env.upstream.body() == {
        "model": "gpt-6-luna",
        "input": "17 degrees",
        "questions": [question],
    }
    done = await cli(env.sock, "model", "list")
    assert "openai/gpt-6-luna\ttrue\n" in done.out
    assert "openai/gpt-4o-mini\tfalse\n" in done.out
    count = len(env.upstream.seen)
    done = await cli(env.sock, *line, "openai/gpt-4o-mini")
    refused(done, "model_not_allowed", 6)
    assert "Models that work: openai/gpt-6-luna" in done.err
    env.providers.component.meter.set_agent_budgets({AGENT: 0.0})
    refused(await cli(env.sock, *line, "openai/gpt-6-luna"), "budget_spent", 7)
    assert len(env.upstream.seen) == count
