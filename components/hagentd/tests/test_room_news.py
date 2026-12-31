"""The news of the rooms: agents hear each message (TASK-276, design section 7.8).

The tests move the clock of the rooms and run the hand-over themselves. One test
uses the task of the service.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from hagent_app.agents import Agent
from hagent_app.agents import store as agent_store
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine import lifecycle
from hagent_app.machine.incus import IncusError
from hagent_app.machine.lifecycle import machine_name
from hagent_app.rooms import news, store
from hagent_app.rooms import service as service_module
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.wait import WAIT_SECONDS, wait_until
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


async def test_a_talk_with_no_break_waits_at_most_30_seconds(talk: Talk) -> None:
    (b,) = await _linked(talk.env, "Ben")
    room = await talk.rooms.room(b)
    await talk.hear(b)
    for _ in range(7):
        await talk.rooms.say(room)
        await talk.later(3.75)
        assert await talk.news(b) == []
    await talk.rooms.say(room)
    await talk.later(4)
    assert await talk.spans(b) == [(1, 8, 8)]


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


async def test_a_refused_mention_is_news(talk: Talk) -> None:
    """The agent gets no ``room`` item, so the message must not get lost."""
    a, b = await _linked(talk.env, "Ada", "Ben", max_per_hour=1)
    room = await talk.rooms.room(a, b)
    await talk.hear(b)
    assert _codes(await talk.rooms.post(a, room, b)) == {b.id: None}
    assert _codes(await talk.rooms.post(a, room, b)) == {b.id: "peer_rate_limit"}
    await talk.later()
    assert await talk.spans(b) == [(2, 2, 1)]
    # News does not count for the limit of the pair.
    await talk.rooms.post(a, room)
    await talk.later()
    assert await talk.spans(b) == [(3, 3, 1)]


async def test_the_task_of_the_service_wakes_an_open_read(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(news, "SETTLE", timedelta(seconds=0.3))
    (b,) = await _linked(talk.env, "Ben")
    room = await talk.rooms.room(b)
    await talk.hear(b)
    service = talk.env.rooms.service
    hand_over = service._hand_over_due
    due = asyncio.Event()

    async def observed() -> float | None:
        wait = await hand_over()
        if wait is not None and wait > 0:
            due.set()
        return wait

    monkeypatch.setattr(service, "_hand_over_due", observed)
    inbox = talk.env.machine.inbox
    assert inbox is not None
    poll = asyncio.create_task(talk.env.read(b.id, wait=60))
    try:
        await wait_until(lambda: (b.id, "default") in inbox._polls)
        await talk.rooms.say(room)
        async with asyncio.timeout(WAIT_SECONDS):
            await due.wait()
            # Leave the scheduled wake-up to the service task.
            talk.clock.at += news.SETTLE
            (item,) = await poll
    finally:
        poll.cancel()
        await asyncio.gather(poll, return_exceptions=True)
    assert item["kind"] == "room_news"


# ------------------------------------------------------------ no news


async def _own(talk: Talk, room: str, _a: Agent, b: Agent) -> None:
    await talk.rooms.post(b, room)


async def _withheld(talk: Talk, room: str, a: Agent, b: Agent) -> None:
    await _peers(talk.env, b, accept_from=[])
    await talk.rooms.post(a, room)


async def _after_leave(talk: Talk, room: str, a: Agent, b: Agent) -> None:
    await talk.rooms.agent(b, "POST", f"/{room}/leave")
    await talk.rooms.post(a, room)


async def _leaves_then(talk: Talk, room: str, a: Agent, b: Agent) -> None:
    await talk.rooms.post(a, room)
    await talk.rooms.agent(b, "POST", f"/{room}/leave")


async def _paused(talk: Talk, room: str, a: Agent, _b: Agent) -> None:
    await talk.pause(room, on=True)
    await talk.rooms.post(a, room)
    await talk.rooms.say(room)


async def _mentions_only(talk: Talk, room: str, a: Agent, b: Agent) -> None:
    await talk.hears(room, b, "mentions")
    await talk.rooms.post(a, room)


async def _does_not_hear(talk: Talk, room: str, a: Agent, b: Agent) -> None:
    await talk.hear(b, on=False)
    await talk.rooms.post(a, room)


async def _sender_leaves(talk: Talk, room: str, a: Agent, _b: Agent) -> None:
    await talk.rooms.post(a, room)
    await talk.rooms.agent(a, "POST", f"/{room}/leave")


@pytest.mark.parametrize(
    "act",
    [
        _own,
        _withheld,
        _after_leave,
        _leaves_then,
        _paused,
        _mentions_only,
        _does_not_hear,
        _sender_leaves,
    ],
)
async def test_no_news(talk: Talk, act: Any) -> None:
    a, b = await _linked(talk.env, "Ada", "Ben")
    made = {"name": "W", "agents": [b.id]}
    room = (await talk.rooms.agent(a, "POST", "", made, 201))["id"]
    await talk.hear(b)
    await act(talk, room, a, b)
    await talk.later(60)
    assert await talk.env.db(NEWS) == []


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


async def test_the_own_messages_are_no_news(talk: Talk) -> None:
    a, b = await _linked(talk.env, "Ada", "Ben")
    room = await talk.rooms.room(a, b)
    await talk.hear(a, b)
    await talk.rooms.post(b, room)
    await talk.later()
    assert await talk.spans(b) == []
    assert await talk.spans(a) == [(1, 1, 1)]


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


async def _remove_and_add(talk: Talk, room: str, a: Agent, b: Agent) -> None:
    await _remove(talk, room, a, b)
    await talk.rooms.person("PUT", f"/{room}/members/{b.id}")


async def _only_mentions(talk: Talk, room: str, _a: Agent, b: Agent) -> None:
    await talk.hears(room, b, "mentions")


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


async def _raw_mentions(talk: Talk, room: str, _a: Agent, b: Agent) -> None:
    sql = "UPDATE room_members SET hears = 'mentions' WHERE room_id = ? AND agent_id=?"
    await _set(talk, sql, room, b.id)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (_pause, "room_paused"),
        (_remove, None),
        (_remove_and_add, None),
        (_only_mentions, None),
        (_unlink, "no_message"),
        (_sender_off, "no_message"),
        (_raw_leave, "not_member"),
        (_raw_mentions, "mentions_only"),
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


async def test_what_a_member_hears_is_checked(talk: Talk) -> None:
    a, b = await _linked(talk.env, "Ada", "Ben")
    room = await talk.rooms.room(a)
    path = f"/{room}/members/{a.id}"
    for body in ({}, {"hears": "no"}, {"hears": True}, {"hears": ["all"]}):
        await talk.rooms.person("PATCH", path, body, status=400)
    other = f"/{room}/members/{b.id}"
    await talk.rooms.person("PATCH", other, {"hears": "all"}, status=404)
    bad: list[Any] = [{}, {"hears": None}, {"hears": 1}, {"hears": "on"}, []]
    for wrong in bad:
        await talk.rooms.agent(a, "PUT", "/hearing", wrong, 400)
    found = await talk.member(room, a)
    assert (found["hears"], found["can_hear"]) == ("all", False)
    await talk.hear(a)
    await talk.hears(room, a, "mentions")
    # The other members need it, to answer with or without a mention.
    seen = await talk.rooms.agent(a, "GET", f"/{room}")
    (one,) = seen["members"]
    assert (one["hears"], one["can_hear"]) == ("mentions", True)
    assert "activity" not in one
    assert "quiet" not in seen


# ------------------------------------------------------ the restarts


async def _reboot(talk: Talk, agent: Agent) -> None:
    """The operator restarts the machine."""
    machine = talk.env.machine
    await machine.step(agent.id, "restart")
    await wait_until(lambda: agent.id not in machine._steps)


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


async def test_the_reset_runs_before_the_machine_boots(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The program can say that it can hear before the start call returns."""
    (b,) = await _linked(talk.env, "Ben")
    room = await talk.rooms.room(b)
    await talk.hear(b)
    incus = talk.env.machine._machines()._incus
    before = incus.set_state
    seen: list[bool] = []

    async def set_state(name: str, action: Any, *args: Any, **kw: Any) -> None:
        await before(name, action, *args, **kw)
        if action == "start":
            seen.append((await talk.member(room, b))["can_hear"])
            await talk.hear(b)

    monkeypatch.setattr(incus, "set_state", set_state)
    await _reboot(talk, b)
    assert seen == [False]
    assert (await talk.member(room, b))["can_hear"] is True


async def test_the_app_restart_keeps_what_the_program_said(talk: Talk) -> None:
    """The machine runs on, so its program does not say it again."""
    (b,) = await _linked(talk.env, "Ben")
    room = await talk.rooms.room(b)
    await talk.hear(b)
    await _restart(talk.rooms)
    await talk.env.machine.converge(b.id)
    await talk.env.machine.ensure(b.id)
    assert (await talk.member(room, b))["can_hear"] is True


async def test_news_starts_a_machine_that_crashed(talk: Talk) -> None:
    (b,) = await _linked(talk.env, "Ben")
    room = await talk.rooms.room(b)
    await talk.hear(b)
    name = machine_name(talk.env.machine._machines().config, b.id)
    talk.env.fake.instances[name]["status"] = "Stopped"
    await talk.rooms.say(room)
    await talk.later()
    await wait_until(lambda: talk.env.fake.instances[name]["status"] == "Running")
    await talk.hear(b)
    await talk.later(0)
    assert await talk.spans(b) == [(1, 1, 1)]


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


async def test_a_failed_start_runs_again_after_a_time(broken: Broken) -> None:
    await broken.talk.rooms.say(broken.room)
    assert await broken.later(5) == 1
    # 1, 2, 4, 8 and 16 minutes, then each 30 minutes.
    for minutes in (1, 2, 4, 8, 16, 30, 30):
        assert await broken.later(minutes * 60 - 1) == 0
        assert await broken.later(1) == 1
    broken.broken = False
    assert await broken.later(30 * 60) == 1
    assert broken.status == "Running"
    assert await broken.wakes() == []
    # A program that never says that it can hear makes no more starts.
    await broken.talk.rooms.say(broken.room)
    assert await broken.later(3600) == 0
    await broken.talk.hear(broken.agent)
    await broken.talk.later(0)
    assert await broken.talk.spans(broken.agent) == [(1, 2, 2)]


async def test_a_failed_start_runs_again_for_a_new_message(broken: Broken) -> None:
    await broken.talk.rooms.say(broken.room)
    assert await broken.later(5) == 1
    broken.broken = False
    broken.talk.clock.at += timedelta(seconds=1)
    await broken.talk.rooms.say(broken.room)
    assert await broken.later(5) == 1
    assert broken.status == "Running"


async def test_a_failed_start_runs_again_after_an_app_restart(broken: Broken) -> None:
    await broken.talk.rooms.say(broken.room)
    assert await broken.later(5) == 1
    await _restart(broken.talk.rooms)
    broken.broken = False
    assert await broken.later(60) == 1
    assert broken.status == "Running"


async def test_a_machine_that_the_operator_stopped_stays_off(broken: Broken) -> None:
    env = broken.talk.env
    await broken.talk.rooms.say(broken.room)
    assert await broken.later(5) == 1
    await env.machine.step(broken.agent.id, "stop")
    await wait_until(lambda: broken.agent.id not in env.machine._steps)
    await broken.talk.rooms.say(broken.room)
    # The task has no time to wait for either.
    assert await broken.talk.later(3600) is None
    assert await broken.later(3600) == 0
    # The start of the operator fails: the hold is over, so the news tries.
    await env.machine.step(broken.agent.id, "start")
    await wait_until(lambda: broken.agent.id not in env.machine._steps)
    await wait_until(lambda: len(broken.starts) >= 3)
    harness = env.machine._harness
    assert harness is not None
    await wait_until(lambda: not harness._starts)
    broken.broken = False
    assert await broken.later(3600) >= 1
    assert broken.status == "Running"


async def _app_start(broken: Broken) -> None:
    """The host restarted, and Incus is not ready."""
    with pytest.raises(IncusError):
        await broken.talk.env.machine.converge(broken.agent.id)


async def _two_app_starts(broken: Broken) -> None:
    await _app_start(broken)
    await _app_start(broken)


async def _operator_restart(broken: Broken) -> None:
    await _reboot(broken.talk, broken.agent)


async def _mention(broken: Broken) -> None:
    await broken.talk.rooms.say(broken.room, broken.agent)
    await wait_until(lambda: len(broken.starts) == 1)


async def _news_then_pause(broken: Broken) -> None:
    await broken.talk.rooms.say(broken.room)
    assert await broken.later(5) == 1
    await broken.talk.pause(broken.room, on=True)
    assert await broken.later(3600) == 0
    assert await broken.wakes() == []
    await broken.talk.pause(broken.room, on=False)


@pytest.mark.parametrize(
    "way", [_app_start, _two_app_starts, _operator_restart, _mention, _news_then_pause]
)
async def test_each_failed_start_lets_the_next_message_start(
    broken: Broken, way: Callable[[Broken], Awaitable[None]]
) -> None:
    await way(broken)
    await broken.later(0)
    assert broken.status == "Stopped"
    # No message waits, so nothing starts the machine.
    before = len(broken.starts)
    assert await broken.later(3600) == 0
    await broken.talk.rooms.say(broken.room)
    assert await broken.later(4) == 0
    assert await broken.later(1) == 1
    broken.broken = False
    assert await broken.later(60) == 1
    assert broken.status == "Running"
    assert len(broken.starts) == before + 2
    # The program of now never says that it can hear: no more starts.
    name = machine_name(broken.talk.env.machine._machines().config, broken.agent.id)
    broken.talk.env.fake.instances[name]["status"] = "Stopped"
    await broken.talk.rooms.say(broken.room)
    assert await broken.later(3600) == 0
    assert await broken.wakes() == []


async def test_an_agent_that_is_off_does_not_start(broken: Broken) -> None:
    """A person turns the agent off after the hand-over looked at it."""
    broken.broken = False
    await _set(broken.talk, "UPDATE agents SET enabled = 0")
    await broken.talk.env.machine.ensure(broken.agent.id)
    assert (broken.starts, broken.status) == ([], "Stopped")
    await _set(broken.talk, "UPDATE agents SET enabled = 1")
    await broken.talk.env.machine.ensure(broken.agent.id)
    assert broken.status == "Running"


async def test_a_wish_ends_with_its_news(broken: Broken) -> None:
    await broken.talk.rooms.say(broken.room)
    assert await broken.later(5) == 1
    path = f"/{broken.room}/members/{broken.agent.id}"
    await broken.talk.rooms.person("DELETE", path)
    assert await broken.later(3600) == 0
    assert await broken.wakes() == []


# ------------------------------------------ what the hand-over waits for


async def test_the_hand_over_waits_for_a_pending_mention(talk: Talk) -> None:
    """The router can still refuse it, and then its message is news."""
    a, b = await _linked(talk.env, "Ada", "Ben")
    room = await talk.rooms.room(a, b)
    await talk.hear(b)
    service = talk.env.rooms.service
    submit = service._submit

    async def busy(*_args: Any, **_kw: Any) -> Any:
        raise RuntimeError

    service._submit = busy
    await talk.rooms.post(a, room)
    await talk.rooms.post(a, room, b)
    await talk.rooms.post(a, room)
    await talk.later()
    assert await talk.spans(b) == [(1, 1, 1)]
    await talk.later(3600)
    assert await talk.spans(b) == []
    (mention,) = await service._run(store.pending)
    await service._run(lambda c: store.settle(c, mention, "peer_off"))
    service._submit = submit
    await talk.later(0)
    assert await talk.spans(b) == [(2, 3, 2)]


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


async def test_an_agent_that_is_on_again_gets_its_news(talk: Talk) -> None:
    (b,) = await _linked(talk.env, "Ben")
    room = await talk.rooms.room(b)
    await talk.hear(b)
    async with talk.env.machine._agent_lock(b.id):
        await talk.env.h.agents.set_enabled(b.id, enabled=False)
        await talk.rooms.say(room)
        assert await talk.later(60) is None
        assert await talk.env.db(NEWS) == []
        # Let the task of the service end its look.
        await asyncio.sleep(0.2)
        await talk.env.h.agents.set_enabled(b.id, enabled=True)

        async def there() -> bool:
            return len(await talk.env.db(NEWS)) == 1

        await _until(there)


async def test_a_run_reads_each_agent_once_in_small_groups(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(news, "GROUP", 2)
    agents = await _linked(talk.env, "Ada", "Ben", "Cid")
    rooms = [await talk.rooms.room(*agents) for _ in range(3)]
    await talk.hear(*agents)
    service = talk.env.rooms.service
    await service.stop()
    for room in rooms:
        await talk.env.db(
            "INSERT INTO room_messages (room_id, id, sender_kind, sender_id, at, text)"
            " VALUES (?, 1, 'agent', ?, ?, 'x')",
            room,
            agents[0].id,
            talk.clock().isoformat(),
        )
        await talk.env.db("UPDATE rooms SET last_message = 1 WHERE id = ?", room)
    service._db = talk.env.ctx.db
    read: list[str] = []
    groups: list[int] = []
    find, hand_over, run = agent_store.find_agent, news.hand_over, service._run
    # The machines can still start after the change of their links, and each start
    # reads its agent for the metadata files. Count only the reads of the room run.
    # One thread runs all work on the database, one after the other.
    of_the_run = False

    def counted(conn: sqlite3.Connection, agent_id: str) -> Any:
        if of_the_run:
            read.append(agent_id)
        return find(conn, agent_id)

    async def marked(work: Callable[[sqlite3.Connection], Any]) -> Any:
        def inside(conn: sqlite3.Connection) -> Any:
            nonlocal of_the_run
            of_the_run = True
            try:
                return work(conn)
            finally:
                of_the_run = False

        return await run(inside)

    def grouped(conn: sqlite3.Connection, members: Any, **kw: Any) -> Any:
        groups.append(len(members))
        return hand_over(conn, members, **kw)

    monkeypatch.setattr(service, "wake", None)
    monkeypatch.setattr(service, "_run", marked)
    monkeypatch.setattr(agent_store, "find_agent", counted)
    monkeypatch.setattr(news, "hand_over", grouped)
    await talk.later()
    assert sorted(read) == sorted(a.id for a in agents)
    assert groups == [2, 2, 2, 2, 1]
    assert len(await talk.env.db(NEWS)) == 6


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


async def test_the_app_repairs_the_state_of_an_older_release(talk: Talk) -> None:
    """The older release makes a member with no cursor, and a message of a person
    does not end the quiet state."""
    a, b = await _linked(talk.env, "Ada", "Ben")
    room, quiet = await talk.rooms.room(a, b), await talk.rooms.room(a, b)
    await talk.hear(b)
    await _fill(talk, room, a, 3)
    await _fill(talk, quiet, a, 30)
    await talk.later()
    await talk.spans(b)
    await talk.rooms.say(quiet)
    await talk.env.db("UPDATE rooms SET quiet_after = 30 WHERE id = ?", quiet)
    await talk.rooms.person("DELETE", f"/{room}/members/{b.id}")
    await talk.env.db(
        "INSERT INTO room_members (room_id, agent_id, joined, granted, added_at)"
        " VALUES (?, ?, 9, 1, 't')",
        room,
        b.id,
    )
    await talk.later(60)
    assert await talk.spans(b) == []
    await _restart(talk.rooms)
    assert (await talk.rooms.person("GET", f"/{quiet}"))["quiet"] is False
    await talk.rooms.say(room)
    await talk.later(60)
    assert await talk.spans(b) == [(31, 31, 1), (4, 4, 1)]
    # A quiet room with no person stays quiet.
    await _fill(talk, quiet, a, 31)
    await _restart(talk.rooms)
    assert (await talk.rooms.person("GET", f"/{quiet}"))["quiet"] is True


async def test_the_changes_of_hearing_have_a_limit(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_module, "MAX_CHANGES", 3)
    a, b = await _linked(talk.env, "Ada", "Ben")
    for on in (True, False, True):
        await talk.hear(b, on=on)
    refused = await talk.rooms.agent(b, "PUT", "/hearing", {"hears": False}, 429)
    assert refused["error"]["code"] == "rate_limited"
    # A repeat changes nothing, so it is always good.
    await talk.hear(b)
    # The limit is of one agent, and the reset of the app has none.
    await talk.hear(a)
    await talk.env.rooms.service.forget_hearing(talk.env.ctx.db, b.id)
    monkeypatch.setattr(service_module, "CHANGE_SECONDS", 0.0)
    await talk.hear(b)


# ---------------------------------------------------- the quiet state


async def _chatter(
    talk: Talk, room: str, one: Agent, two: Agent, *, mention: bool
) -> int:
    """Two agents that answer each item at once. Return their number of posts."""
    posts = 1
    await talk.rooms.post(one, room, *([two] if mention else []))
    for _ in range(100):
        one, two = two, one
        if mention:
            await _settled(talk)
            found = await talk.rooms.items(one)
        else:
            await talk.later()
            found = await talk.news(one)
        if not found:
            return posts
        await talk.env.ack(one.id, *[i["id"] for i in found])
        await talk.rooms.post(one, room, *([two] if mention else []))
        posts += 1
    return posts


async def _settled(talk: Talk) -> None:
    """Each accepted mention has its item."""

    async def there() -> bool:
        rows = await talk.env.db(
            "SELECT 1 FROM room_mentions n WHERE n.state != 'refused' AND NOT EXISTS"
            " (SELECT 1 FROM machine_inbox i WHERE i.invocation_id = n.invocation_id)"
        )
        return not rows

    await _until(there)


@pytest.mark.parametrize("mention", [False, True], ids=["plain", "with_mentions"])
async def test_two_agents_that_always_answer_stop(talk: Talk, mention: bool) -> None:
    a, b = await _linked(talk.env, "Ada", "Ben", max_per_hour=120)
    room = await talk.rooms.room(a, b)
    await talk.hear(a, b)
    # The message number 30 still wakes, and its answer wakes nobody.
    posts = await _chatter(talk, room, a, b, mention=mention)
    assert posts == store.QUIET_POSTS + 1
    assert (await talk.rooms.person("GET", f"/{room}"))["quiet"] is True


async def _hours_later(talk: Talk, _room: str) -> None:
    await talk.later(3 * 3600)


async def _app_restart(talk: Talk, _room: str) -> None:
    await _restart(talk.rooms)


async def _reaction(talk: Talk, room: str) -> None:
    path = f"/{room}/messages/1/reactions"
    await talk.rooms.person("PUT", path, {"emoji": "👍"})


async def _short_pause(talk: Talk, room: str) -> None:
    await talk.pause(room, on=True)
    await talk.pause(room, on=False)


async def _fill(talk: Talk, room: str, agent: Agent, count: int) -> None:
    for _ in range(count):
        await talk.rooms.post(agent, room)


@pytest.mark.parametrize("act", [_hours_later, _app_restart, _reaction, _short_pause])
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


async def test_a_person_wakes_an_agent_in_a_quiet_room(talk: Talk) -> None:
    a, b = await _linked(talk.env, "Ada", "Ben")
    room = await talk.rooms.room(a, b)
    await _fill(talk, room, a, 31)
    assert _codes(await talk.rooms.say(room, b)) == {b.id: None}


async def test_a_message_of_a_person_before_a_fast_talk_still_arrives(
    talk: Talk,
) -> None:
    a, b = await _linked(talk.env, "Ada", "Ben")
    room = await talk.rooms.room(a, b)
    await talk.hear(b)
    await talk.rooms.say(room)
    await _fill(talk, room, a, 40)
    await talk.later()
    assert await talk.spans(b) == [(1, 31, 31)]


async def test_a_slow_talk_does_not_make_a_room_quiet(talk: Talk) -> None:
    a, b = await _linked(talk.env, "Ada", "Ben")
    room = await talk.rooms.room(a, b)
    await _fill(talk, room, a, 15)
    talk.clock.at += timedelta(minutes=61)
    await _fill(talk, room, a, 29)
    assert (await talk.rooms.person("GET", f"/{room}"))["quiet"] is False
    assert _codes(await talk.rooms.post(a, room, b)) == {b.id: None}
    assert (await talk.rooms.person("GET", f"/{room}"))["quiet"] is True


# --------------------------------------------------------- the activity


async def test_the_activity_of_a_member(talk: Talk) -> None:
    a, b = await _linked(talk.env, "Ada", "Ben")
    room, other = await talk.rooms.room(a, b), await talk.rooms.room(a, b)
    await talk.hear(b)

    async def activity() -> Any:
        return (await talk.member(room, b))["activity"]

    def events() -> int:
        found = [e for e in talk.rooms.events if e.action == "activity"]
        assert all(e.data == {"agent_id": b.id} for e in found)
        return len([e for e in found if e.id == room])

    # A read with no item is no activity.
    await talk.rooms.agent(b, "GET", f"/{room}/messages")
    assert (await activity(), events()) == (None, 0)
    await talk.rooms.post(a, room)
    await talk.later()
    assert (await activity(), events()) == ("waiting", 1)
    # The program can take an item before it has time for it.
    (item,) = await talk.news(b)
    assert await activity() == "waiting"
    await talk.rooms.agent(b, "GET", f"/{other}/messages")
    assert await activity() == "waiting"
    await talk.rooms.agent(b, "GET", f"/{room}/messages?after=0")
    assert (await activity(), events()) == ("reading", 2)
    await talk.rooms.agent(b, "GET", f"/{room}/messages?after=0")
    assert events() == 2
    assert (await talk.member(other, b))["activity"] is None
    await talk.env.ack(b.id, item["id"])
    assert (await activity(), events()) == (None, 3)
    # A mention.
    await talk.rooms.post(a, room, b)
    await talk.rooms.queued(b)
    assert (await activity(), events()) == ("waiting", 4)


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


async def test_quiet_and_pair_news_across_rooms(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(news, "NEWS_PER_HOUR", 2, raising=False)
    a, b, c = await _linked(talk.env, "Ada", "Ben", "Cid")
    first, second = [await talk.rooms.room(a, b, c) for _ in range(2)]
    await talk.hear(b)
    for room in (first, second):
        await talk.rooms.post(a, room)
        await talk.later()
        assert await talk.spans(b) == [(1, 1, 1)]
    await _restart(talk.rooms)
    await talk.rooms.post(a, first)
    await talk.later()
    assert await talk.spans(b) == []
    assert not (await talk.rooms.person("GET", f"/{first}"))["quiet"]
    await talk.rooms.post(c, first)
    await talk.later()
    assert await talk.spans(b) == [(3, 3, 1)]
    await talk.rooms.say(second)
    await talk.later()
    assert await talk.spans(b) == [(2, 2, 1)]
    await talk.later(3600)
    await talk.rooms.post(a, second)
    await talk.later()
    assert await talk.spans(b) == [(3, 3, 1)]
