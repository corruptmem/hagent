"""The news of the rooms: agents hear each message (TASK-276, design section 7.8).

The tests move the clock of the rooms and run the hand-over themselves. One test
uses the task of the service.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from hagent_app.agents import Agent
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine import lifecycle
from hagent_app.machine.incus import IncusError
from hagent_app.machine.lifecycle import machine_name
from hagent_app.rooms import news
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.wait import wait_until
from test_machine_a2a import _peers
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_rooms import Rooms, _codes, _linked, _restart, _until
from test_rooms import rooms as rooms  # noqa: PLC0414 - the fixture

pytestmark = pytest.mark.usefixtures("small_numbers")

NEWS = "SELECT * FROM machine_inbox WHERE kind = 'room_news'"


@dataclass
class Clock:
    """The room clock advances only when a test moves it."""

    at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __call__(self) -> datetime:
        return self.at


@dataclass
class Talk:
    """A room with a clock."""

    rooms: Rooms
    clock: Clock = field(default_factory=Clock)

    @property
    def env(self) -> Env:
        return self.rooms.env

    async def later(self, seconds: float = 5) -> float | None:
        """Move the clock, and hand over what is due then."""
        self.clock.at += timedelta(seconds=seconds)
        return await self.env.rooms.service._hand_over_due()

    async def hear(self, *agents: Agent, on: bool = True) -> None:
        for agent in agents:
            found = await self.rooms.agent(
                agent, "PUT", "/hearing", {"hears": on}, status=200
            )
            assert found == {"hears": on}

    async def news(self, agent: Agent) -> list[dict[str, Any]]:
        """The news that the agent reads now."""
        return [i for i in await self.env.read(agent.id) if i["kind"] == "room_news"]

    async def spans(self, agent: Agent) -> list[tuple[int, int, int]]:
        """``from``, ``to`` and ``count`` of the news. The agent ends it."""
        found = await self.news(agent)
        if found:
            await self.env.ack(agent.id, *[i["id"] for i in found])
        return [(i["data"]["from"], i["data"]["to"], i["data"]["count"]) for i in found]

    async def member(self, room: str, agent: Agent) -> dict[str, Any]:
        found = await self.rooms.person("GET", f"/{room}")
        (one,) = [m for m in found["members"] if m["agent_id"] == agent.id]
        return cast("dict[str, Any]", one)

    async def hears(self, room: str, agent: Agent, value: str) -> None:
        path = f"/{room}/members/{agent.id}"
        await self.rooms.person("PATCH", path, {"hears": value})

    async def pause(self, room: str, *, on: bool) -> None:
        await self.rooms.person("PATCH", f"/{room}", {"paused": on})


@pytest.fixture
async def talk(rooms: Rooms) -> AsyncIterator[Talk]:
    found = Talk(rooms)
    rooms.env.rooms.service.now = found.clock
    yield found


# ----------------------------------------------------------- the item


async def test_several_messages_are_one_item(talk: Talk) -> None:
    a, b = await _linked(talk.env, "Ada", "Ben")
    room = await talk.rooms.room(a, b)
    await talk.hear(b)
    await talk.rooms.say(room, text="one")
    await talk.rooms.post(a, room, text="two")
    # Not before 5 s after the last message.
    wait = await talk.later(4)
    assert wait is not None
    assert 0 < wait <= 1
    assert await talk.news(b) == []
    await talk.later(1)
    (item,) = await talk.news(b)
    assert item["data"] == {
        "room": {"id": room, "name": "Work"},
        "from": 1,
        "to": 2,
        "count": 2,
    }
    assert (item["inbox"], item["cause"]) == ("default", "room")
    assert item["cause_text"] == "New messages in Work"
    assert item["invocation_id"] is None
    # Ada did not say that it can hear, and nothing comes two times.
    assert await talk.later(60) is None
    assert await talk.news(b) == []
    assert len(await talk.env.db(NEWS)) == 1


async def test_a_queued_item_grows_and_a_leased_item_does_not(talk: Talk) -> None:
    (b,) = await _linked(talk.env, "Ben")
    room = await talk.rooms.room(b)
    await talk.hear(b)
    await talk.rooms.say(room)
    await talk.later()
    await talk.rooms.say(room)
    await talk.later(0)
    (item,) = await talk.news(b)
    assert (item["data"]["from"], item["data"]["to"]) == (1, 2)
    assert item["data"]["count"] == 2
    await talk.rooms.say(room)
    await talk.later()
    assert await talk.spans(b) == [(3, 3, 1)]


async def test_a_mention_comes_at_once_and_is_no_news(talk: Talk) -> None:
    a, b, c = await _linked(talk.env, "Ada", "Ben", "Cid")
    room = await talk.rooms.room(a, b, c)
    await talk.hear(b, c)
    await talk.rooms.post(a, room, b)
    assert len(await talk.rooms.items(b, wait=20)) == 1
    await talk.later()
    assert await talk.news(b) == []
    assert await talk.spans(c) == [(1, 1, 1)]


# ------------------------------------------------------------ no news


async def test_a_withheld_message_does_not_count(talk: Talk) -> None:
    a, b, c = await _linked(talk.env, "Ada", "Ben", "Cid")
    made = {"name": "W", "agents": [b.id, c.id]}
    room = (await talk.rooms.agent(a, "POST", "", made, 201))["id"]
    await _peers(talk.env, b, send_to=[c.id], accept_from=[c.id])
    await talk.hear(b)
    for sender in (a, c, a, c, a):
        await talk.rooms.post(sender, room)
    await talk.later()
    assert await talk.spans(b) == [(2, 4, 2)]


async def test_an_agent_outside_the_room_learns_nothing(talk: Talk) -> None:
    a, b, out = await _linked(talk.env, "Ada", "Ben", "Out")
    room = await talk.rooms.room(a, b)
    await talk.hear(a, b, out)
    await talk.rooms.say(room)
    await talk.rooms.post(a, room)
    await talk.later(60)
    rows = await talk.env.db(NEWS)
    assert {r["agent_id"] for r in rows} == {a.id, b.id}
    assert [i for i in await talk.env.read(out.id) if i["kind"] != "wake"] == []


async def _pause(talk: Talk, room: str, _a: Agent, _b: Agent) -> None:
    await talk.pause(room, on=True)


async def _remove(talk: Talk, room: str, _a: Agent, b: Agent) -> None:
    await talk.rooms.person("DELETE", f"/{room}/members/{b.id}")


async def _unlink(talk: Talk, _room: str, _a: Agent, b: Agent) -> None:
    await _peers(talk.env, b, accept_from=[])


async def _sender_off(talk: Talk, _room: str, a: Agent, _b: Agent) -> None:
    await talk.env.h.agents.set_enabled(a.id, enabled=False)


async def _set(talk: Talk, sql: str, *args: Any) -> None:
    """A change that no other code sees: only the check of the read is left."""
    await talk.env.db(sql, *args)


async def _raw_leave(talk: Talk, room: str, _a: Agent, b: Agent) -> None:
    sql = "DELETE FROM room_members WHERE room_id = ? AND agent_id = ?"
    await _set(talk, sql, room, b.id)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (_pause, "room_paused"),
        (_remove, None),
        (_unlink, "no_message"),
        (_sender_off, "no_message"),
        (_raw_leave, "not_member"),
    ],
)
async def test_a_change_applies_to_news_that_waits(
    talk: Talk, change: Any, code: str | None
) -> None:
    a, b = await _linked(talk.env, "Ada", "Ben")
    made = {"name": "W", "agents": [b.id]}
    room = (await talk.rooms.agent(a, "POST", "", made, 201))["id"]
    await talk.hear(b)
    await talk.rooms.post(a, room)
    await talk.later()
    await change(talk, room, a, b)
    assert await talk.news(b) == []
    (row,) = await talk.env.db(NEWS)
    assert (row["state"], row["attempt"]) == ("expired", 0)
    item = inbox_rows.Item.from_row(row)
    assert item.data.get("refused", {}).get("code") == code


# --------------------------------------------- where the news starts


async def test_old_messages_are_no_news(talk: Talk) -> None:
    a, b, c = await _linked(talk.env, "Ada", "Ben", "Cid")
    room = await talk.rooms.room(a, b)
    await talk.rooms.post(a, room)
    # The first time that the program can hear.
    await talk.hear(b, c)
    await talk.later(60)
    assert await talk.spans(b) == []
    # A join.
    await talk.rooms.person("PUT", f"/{room}/members/{c.id}")
    await talk.later(60)
    assert await talk.spans(c) == []
    # The end of a pause.
    await talk.pause(room, on=True)
    await talk.rooms.post(a, room)
    await talk.pause(room, on=False)
    # A change of the pause to the same value moves nothing.
    await talk.rooms.post(a, room)
    await talk.pause(room, on=False)
    await talk.later()
    assert await talk.spans(b) == [(3, 3, 1)]
    assert await talk.spans(c) == [(3, 3, 1)]
    # From mentions to all.
    await talk.hears(room, b, "mentions")
    await talk.rooms.post(a, room)
    await talk.hears(room, b, "all")
    await talk.rooms.post(a, room)
    # The same value again moves nothing.
    await talk.hears(room, b, "all")
    await talk.hear(b)
    await talk.later()
    assert await talk.spans(b) == [(5, 5, 1)]
    assert await talk.spans(c) == [(4, 5, 2)]


# ------------------------------------------------------ the restarts


async def test_a_crash_before_the_hand_over_loses_nothing(talk: Talk) -> None:
    (b,) = await _linked(talk.env, "Ben")
    room = await talk.rooms.room(b)
    await talk.hear(b)
    await talk.rooms.say(room)
    await talk.env.rooms.stop()
    assert await talk.env.db(NEWS) == []
    talk.clock.at += timedelta(seconds=5)
    await talk.env.rooms.start(talk.env.ctx)
    # The task of the service does it: nothing pokes it.

    async def there() -> bool:
        return len(await talk.env.db(NEWS)) == 1

    await _until(there)
    assert await talk.spans(b) == [(1, 1, 1)]


async def test_a_crash_after_the_hand_over_repeats_nothing(talk: Talk) -> None:
    (b,) = await _linked(talk.env, "Ben")
    room = await talk.rooms.room(b)
    await talk.hear(b)
    await talk.rooms.say(room)
    # The app stops before it can tell the machine about the item.
    talk.env.rooms.service.deliver = None
    await talk.later()
    await _restart(talk.rooms)
    await talk.later(60)
    assert await talk.spans(b) == [(1, 1, 1)]
    assert len(await talk.env.db(NEWS)) == 1


async def test_the_item_and_the_cursor_are_one_step(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    (b,) = await _linked(talk.env, "Ben")
    room = await talk.rooms.room(b)
    await talk.hear(b)
    await talk.rooms.say(room)
    # The write of the cursor fails after the write of the item.
    await talk.env.db(
        "CREATE TRIGGER broken BEFORE UPDATE OF heard ON room_members"
        " BEGIN SELECT RAISE(ABORT, 'crash'); END"
    )
    assert await talk.later() == news.RETRY_SECONDS
    assert await talk.env.db(NEWS) == []
    await talk.env.db("DROP TRIGGER broken")
    # A full inbox also keeps the messages for the next try.
    with monkeypatch.context() as patch:
        patch.setattr(inbox_rows, "MAX_WAITING_ITEMS", 0)
        assert await talk.later(0) == news.RETRY_SECONDS
    assert await talk.env.db(NEWS) == []
    await talk.later(0)
    assert await talk.spans(b) == [(1, 1, 1)]


# -------------------------------------------- a machine that does not start


@pytest.fixture
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed start does not wait for the clean-up of Incus."""
    monkeypatch.setattr(lifecycle, "BUSY_WAIT_SECONDS", 0.001)


@dataclass
class Broken:
    """An agent whose machine is off. The start fails until ``mend``."""

    talk: Talk
    agent: Agent
    room: str
    starts: list[str] = field(default_factory=list)
    broken: bool = True

    @property
    def status(self) -> str:
        name = machine_name(self.talk.env.machine._machines().config, self.agent.id)
        return str(self.talk.env.fake.instances[name]["status"])

    async def later(self, seconds: float) -> int:
        """Move the clock. Return the number of starts that ran then."""
        before = len(self.starts)
        await self.talk.later(seconds)
        harness = self.talk.env.machine._harness
        assert harness is not None
        await wait_until(lambda: not harness._starts)
        return len(self.starts) - before

    async def wakes(self) -> list[Any]:
        return await self.talk.env.db("SELECT * FROM room_wakes")


@pytest.fixture(params=["provision", "start"])
async def broken(
    talk: Talk,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    no_wait: None,
) -> Broken:
    """The start fails before the app resets ``can_hear`` (``provision``), or
    after it (``start``)."""
    (b,) = await _linked(talk.env, "Ben")
    room = await talk.rooms.room(b)
    await talk.hear(b)
    found = Broken(talk, b, room)
    machines = talk.env.machine._machines()
    name = machine_name(machines.config, b.id)
    talk.env.fake.instances[name]["status"] = "Stopped"
    provision, start = machines.provision, machines._start_machine

    async def count(agent_id: str) -> Any:
        found.starts.append(agent_id)
        if found.broken and request.param == "provision":
            raise IncusError(500, "down")
        return await provision(agent_id)

    async def fail(agent_id: str) -> Any:
        talk.env.fake.failing_starts = 1000 if found.broken else 0
        return await start(agent_id)

    monkeypatch.setattr(machines, "provision", count)
    monkeypatch.setattr(machines, "_start_machine", fail)
    return found


# ------------------------------------------ what the hand-over waits for


async def test_news_waits_for_an_agent_that_is_off(talk: Talk) -> None:
    (b,) = await _linked(talk.env, "Ben")
    room = await talk.rooms.room(b)
    await talk.hear(b)
    await talk.rooms.say(room)
    await talk.later()
    # A step of the machine holds the lock, so the machine does not stop.
    async with talk.env.machine._agent_lock(b.id):
        await talk.env.h.agents.set_enabled(b.id, enabled=False)
        # The channel refuses the read, so no read takes the news (TASK-292.12).
        status, body = await talk.env.call(b.id, "GET", "/inbox")
        assert (status, body["error"]["code"]) == (403, "agent_off")
        (row,) = await talk.env.db(NEWS)
        assert (row["state"], row["attempt"]) == ("queued", 0)
        await talk.env.h.agents.set_enabled(b.id, enabled=True)
        assert await talk.spans(b) == [(1, 1, 1)]


async def test_a_fault_of_one_member_does_not_stop_the_others(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, c = await _linked(talk.env, "Ada", "Ben", "Cid")
    room = await talk.rooms.room(a, b, c)
    await talk.hear(a, b, c)
    put, next_wake = inbox_rows.put_news, news._next_wake
    service = talk.env.rooms.service
    started: list[str] = []
    # The machines can still start after the change of their links, and the end
    # of a start ends a wish.
    talk.env.machine._machines().started = None
    # Only this test runs the hand-over.
    task = service._news
    assert task is not None
    task.cancel()
    await asyncio.wait([task])

    def bad_put(conn: sqlite3.Connection, agent_id: str, *args: Any, **kw: Any) -> Any:
        found = put(conn, agent_id, *args, **kw)
        if agent_id == a.id:
            raise ValueError
        return found

    def bad_wake(conn: sqlite3.Connection, row: sqlite3.Row, *args: Any) -> Any:
        if row["agent_id"] == b.id:
            raise ValueError
        return next_wake(conn, row, *args)

    with monkeypatch.context() as patch:
        patch.setattr(news, "put_news", bad_put)
        patch.setattr(news, "_next_wake", bad_wake)
        patch.setattr(service, "wake", started.append)
        await talk.rooms.say(room)
        assert await talk.later() == news.RETRY_SECONDS
        assert started == [c.id]
        # The item of the member with the fault went back too.
        assert {r["agent_id"] for r in await talk.env.db(NEWS)} == {b.id, c.id}
    await talk.later(30)
    for agent in (a, b, c):
        assert await talk.spans(agent) == [(1, 1, 1)]


# ---------------------------------------------------- the quiet state


async def _app_restart(talk: Talk, _room: str) -> None:
    await _restart(talk.rooms)


async def _reaction(talk: Talk, room: str) -> None:
    path = f"/{room}/messages/1/reactions"
    await talk.rooms.person("PUT", path, {"emoji": "👍"})


async def _fill(talk: Talk, room: str, agent: Agent, count: int) -> None:
    for _ in range(count):
        await talk.rooms.post(agent, room)


@pytest.mark.parametrize("act", [_app_restart, _reaction])
async def test_only_a_person_ends_the_quiet_state(talk: Talk, act: Any) -> None:
    a, b = await _linked(talk.env, "Ada", "Ben")
    room = await talk.rooms.room(a, b)
    await talk.hear(b)
    await _fill(talk, room, a, 30)
    await talk.later()
    assert await talk.spans(b) == [(1, 30, 30)]
    await act(talk, room)
    assert _codes(await talk.rooms.post(a, room, b)) == {b.id: "room_quiet"}
    await talk.rooms.post(a, room)
    await talk.later(60)
    assert await talk.spans(b) == []
    # The messages of the quiet time are a part of the next news.
    await talk.rooms.say(room)
    assert (await talk.rooms.person("GET", f"/{room}"))["quiet"] is False
    await talk.later()
    assert await talk.spans(b) == [(31, 33, 3)]
    # The count starts again.
    await _fill(talk, room, a, 29)
    assert _codes(await talk.rooms.post(a, room, b)) == {b.id: None}
    assert _codes(await talk.rooms.post(a, room, b)) == {b.id: "room_quiet"}


# --------------------------------------------------------- the activity


# -------------------------------------------------------- the migration


def test_the_migration_starts_each_member_at_the_newest_message(
    tmp_path: Path,
) -> None:
    (item,) = [f for f in default_source().iterdir() if "room_news" in f.name]
    version = int(item.name.split("_")[0])
    early = tmp_path / "early"
    early.mkdir()
    for one in default_source().iterdir():
        if one.name.endswith(".sql") and int(one.name.split("_")[0]) < version:
            (early / one.name).write_text(one.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    conn.execute(
        "INSERT INTO rooms (id, name, creator_kind, created_at, changed_at,"
        " last_message) VALUES ('room-1', 'W', 'person', 't', 't', 7)"
    )
    conn.execute("INSERT INTO room_members VALUES ('room-1', 'a', 1, 1, 't')")
    migrate(conn)
    row = conn.execute("SELECT hears, heard FROM room_members").fetchone()
    assert tuple(row) == ("all", 7)
    assert conn.execute("SELECT quiet_after FROM rooms").fetchone()[0] is None
    assert conn.execute("SELECT COUNT(*) FROM room_hearing").fetchone()[0] == 0


async def test_a_withheld_message_is_no_news_after_a_new_permission(talk: Talk) -> None:
    """The agent cannot read the old message, so the news does not name it."""
    a, b = await _linked(talk.env, "Ada", "Ben")
    made = {"name": "W", "agents": [b.id]}
    room = (await talk.rooms.agent(a, "POST", "", made, 201))["id"]
    await talk.hear(b)
    # A message that waits keeps the cursor before the withheld one.
    await talk.rooms.say(room)
    await _peers(talk.env, b, accept_from=[])
    await talk.rooms.post(a, room)
    await _peers(talk.env, b, send_to=[a.id], accept_from=[a.id])
    await talk.later()
    assert await talk.spans(b) == [(1, 1, 1)]


async def _reboot(talk: Talk, agent: Agent) -> None:
    """The operator restarts the machine."""
    machine = talk.env.machine
    await machine.step(agent.id, "restart")
    await wait_until(lambda: agent.id not in machine._steps)


async def test_person_deletes_room_and_news(talk: Talk) -> None:
    a, b = await _linked(talk.env, "A", "B")
    room = await talk.rooms.room(a, b)
    await talk.hear(b)
    await talk.rooms.post(a, room)
    await talk.later()
    assert await talk.env.db(NEWS)
    await talk.rooms.person("DELETE", f"/{room}")
    assert not await talk.env.db(NEWS)
    for table in ("rooms", "room_members", "room_messages", "room_wakes"):
        assert not await talk.env.db(f"SELECT * FROM {table}")  # noqa: S608


async def test_the_messages_of_a_reboot_arrive_one_time(talk: Talk) -> None:
    a, b = await _linked(talk.env, "Ada", "Ben")
    room = await talk.rooms.room(a, b)
    await talk.hear(b)
    # One item that the agent has, one that waits.
    await talk.rooms.post(a, room)
    await talk.later()
    (had,) = await talk.news(b)
    await talk.rooms.post(a, room)
    await talk.later()
    await _reboot(talk, b)
    assert (await talk.member(room, b))["can_hear"] is False
    await talk.rooms.post(a, room)
    await talk.later(60)
    # An older program gets no item of a kind that it does not know.
    assert await talk.news(b) == []
    await talk.hear(b)
    await talk.later(0)
    assert await talk.spans(b) == [(2, 3, 2)]
    # The item that the agent had comes back at the end of its lease.
    talk.env.clock.shift += timedelta(hours=1)
    (again,) = await talk.news(b)
    assert (again["id"], again["attempt"]) == (had["id"], 2)
