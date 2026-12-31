"""TASK-295: an older copy of the database gives no number a second time.

An agent remembers the inbox items that it finished and the last message that it read
in each room. The files of the machine do not go back with the database. A number that
came again made the agent ack a new item that it never read.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.machine import inbox as inbox_rows
from hagent_app.rooms import store
from hagent_app.storage import connect, numbers
from hagent_app.storage.database import transaction
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_machine_named_inboxes import _added
from test_machine_unread import _agent
from test_rooms import Rooms
from test_rooms import rooms as rooms  # noqa: PLC0414 - the fixture


class Host:
    """The clocks of a computer."""

    def __init__(self, at: datetime) -> None:
        self.time = at.timestamp()
        self.up = 0.0

    def passes(self, seconds: float) -> None:
        self.time += seconds
        self.up += seconds

    def start(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A new run of the app."""
        run = numbers.Run(lambda: self.time, lambda: self.up)
        monkeypatch.setattr(numbers, "RUN", run)


NOW = datetime(2027, 1, 2, tzinfo=UTC)


def _copy(source: sqlite3.Connection, target: Path | sqlite3.Connection) -> None:
    other = target if isinstance(target, sqlite3.Connection) else connect(target)
    source.backup(other)


def _put(conn: sqlite3.Connection, agent_id: str) -> int:
    with transaction(conn):
        put = inbox_rows.insert_item(
            conn, agent_id, "wake", "app", "Look", {}, now=datetime.now(UTC)
        )
    assert put.item is not None
    return put.item.row_id


async def _restored(env: Env, tmp_path: Path, between: Callable[[], Any]) -> None:
    """Copy the database, do ``between``, and put the copy back."""
    old = tmp_path / "old.db"
    await env.h.db.run(lambda conn: _copy(conn, old))
    await between()

    def back(conn: sqlite3.Connection) -> None:
        source = connect(old)
        _copy(source, conn)
        source.close()

    await env.h.db.run(back)


@pytest.mark.parametrize("burst", [1, 40])
async def test_a_restored_inbox_gives_no_number_again(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, burst: int
) -> None:
    host = Host(NOW)
    host.start(monkeypatch)
    agent = await _agent(env)
    first = await _added(env, agent.id, "before")
    # The agent keeps them in ``ended-items.json``.
    ended = {first}

    async def work() -> None:
        ended.update([await _added(env, agent.id, "work") for _ in range(burst)])
        assert len(ended) == burst + 1

    await _restored(env, tmp_path, work)
    # A fast restart after a burst: more than one item for each second.
    host.passes(2)
    host.start(monkeypatch)
    new = await _added(env, agent.id, "after the restore")
    assert new not in ended
    assert all(int(new[6:]) > int(old[6:]) for old in ended)


async def test_a_restored_room_gives_no_number_again(
    rooms: Rooms, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent takes a message up to its last read number as read."""
    host = Host(NOW)
    host.start(monkeypatch)
    a, b = await rooms.env.machine_agent(), await rooms.env.machine_agent()
    room = await rooms.room(a, b)
    read = [(await rooms.say(room))["id"]]

    async def work() -> None:
        read.extend([(await rooms.say(room))["id"] for _ in range(5)])

    await _restored(rooms.env, tmp_path, work)
    host.passes(2)
    host.start(monkeypatch)
    assert (await rooms.say(room))["id"] > max(read)


async def test_the_numbers_of_one_run_have_no_gap(env: Env) -> None:
    agent = await _agent(env)
    found = [int((await _added(env, agent.id, "x"))[6:]) for _ in range(3)]
    assert found == [found[0], found[0] + 1, found[0] + 2]


def test_a_number_never_goes_down_with_the_clock() -> None:
    host = Host(NOW)
    run = numbers.Run(lambda: host.time, lambda: host.up)
    high = run.next(18)
    assert high == int(NOW.timestamp() * 1000)
    host.passes(3600)
    assert run.next(high) == high + 1
    # The clock goes back, also at a new start.
    host.time -= 7 * 86400
    assert run.next(high) == high + 1
    again = numbers.Run(lambda: host.time, lambda: host.up)
    assert again.next(high) == high + 1


def test_a_clock_that_was_wrong_at_the_start_counts_after_its_repair() -> None:
    """A small computer has no clock of its own: it starts with an old time."""
    host = Host(datetime(1970, 1, 1, tzinfo=UTC))
    run = numbers.Run(lambda: host.time, lambda: host.up)
    assert run.next(18) == 19
    host.passes(60)
    host.time = NOW.timestamp()
    # The time of the start, with the right clock.
    start = NOW - timedelta(seconds=60)
    assert run.next(19) == int(start.timestamp() * 1000)


def test_a_time_far_ahead_does_not_count() -> None:
    host = Host(datetime(2200, 1, 1, tzinfo=UTC))
    assert numbers.Run(lambda: host.time, lambda: host.up).next(18) == 19


def test_the_numbers_fit_in_each_reader() -> None:
    """JavaScript is exact up to 2**53, and a path takes 15 digits of a room number."""
    top = numbers.LATEST * 1000
    assert top < 2**53
    assert store.checked_number(str(top)) == top
    assert inbox_rows.parse_item_id(f"inbox-{top}") == top


async def test_a_gap_in_the_numbers_deletes_no_message(rooms: Rooms) -> None:
    """The room keeps its newest messages, and the numbers do not tell how many."""
    a = await rooms.env.machine_agent()
    room = await rooms.room(a)
    for _ in range(3):
        await rooms.say(room)

    def older(conn: sqlite3.Connection) -> None:
        # As before this rule: the small numbers 1 to 3, some hours ago.
        conn.execute("PRAGMA foreign_keys = OFF")
        first = conn.execute("SELECT MIN(id) FROM room_messages").fetchone()[0]
        at = (datetime.now(UTC) - timedelta(hours=5)).isoformat()
        conn.execute("UPDATE room_messages SET id = id - ? + 1, at = ?", (first, at))
        conn.execute("UPDATE rooms SET last_message = 3")
        conn.execute("PRAGMA foreign_keys = ON")

    await rooms.env.h.db.run(older)
    new = (await rooms.say(room))["id"]
    page = await rooms.person("GET", f"/{room}/messages")
    assert [m["id"] for m in page["messages"]] == [1, 2, 3, new]
