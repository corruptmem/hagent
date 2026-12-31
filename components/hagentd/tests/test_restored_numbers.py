"""TASK-295: an older copy of the database gives no number a second time.

An agent remembers the inbox items that it finished and the last message that it read
in each room. The files of the machine do not go back with the database. A number that
came again made the agent ack a new item that it never read.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine.inbox import Item
from hagent_app.storage import connect, migrate, numbers
from hagent_app.storage.database import transaction
from hagent_app.storage.migrate import NewerDatabaseError, default_source
from helpers.migrations import before
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_machine_named_inboxes import _added
from test_machine_unread import _agent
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


async def test_an_older_app_does_not_open_the_database(tmp_path: Path) -> None:
    """It counts the messages of a room by their numbers, and it would delete the
    messages before a gap."""
    (version,) = [
        int(f.name.split("_")[0])
        for f in default_source().iterdir()
        if f.name.endswith("_numbers_with_gaps.sql")
    ]
    conn = connect(tmp_path / "hagent.db")
    migrate(conn)
    with pytest.raises(NewerDatabaseError):
        migrate(conn, before(tmp_path, version))
    conn.close()


ROOM = {"id": "room-1", "name": "Work"}


@pytest.mark.parametrize("kind", ["news", "trigger", "event"])
async def test_new_work_does_not_go_into_an_item_of_an_earlier_run(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The copy has the item as queued, and the agent finished it after the copy."""
    host = Host(NOW)
    host.start(monkeypatch)
    agent = await _agent(env)
    inbox = env.machine.inbox
    assert inbox is not None

    async def work(number: int) -> Item:
        def news(conn: sqlite3.Connection) -> Item | None:
            span = (number, number, 1)
            with transaction(conn):
                return inbox_rows.put_news(
                    conn, agent.id, ROOM, span, now=datetime.now(UTC)
                ).item

        if kind == "news":
            item = await env.h.db.run(news)
        elif kind == "trigger":
            data = {"trigger": {"id": "t"}, "data": {"n": number}}
            put = await inbox.put(agent.id, "trigger", "app", "T", data, merge_key="t")
            item = put.item
        else:
            body = {"name": "tank", "data": {"n": number}, "merge": True}
            receipt = await inbox.add_event(agent.id, inbox_rows.event_of(body))
            item = await inbox.get(agent.id, receipt.id)
        assert item is not None
        return item

    async def nothing() -> None:
        pass

    old = await work(1)
    # In the same run, the item keeps its number.
    assert (await work(2)).id == old.id
    await _restored(env, tmp_path, nothing)
    host.passes(120)
    host.start(monkeypatch)
    waiter = await inbox.watch(old)
    new = await work(3)
    assert new.row_id > old.row_id
    assert new.data["count"] == 3
    assert new.trace_id == old.trace_id
    assert await inbox.get(agent.id, old.id) is None
    # One item stays, with one number in this run.
    assert (await work(4)).id == new.id
    rows = await env.h.db.run(
        lambda c: c.execute(
            "SELECT i.id, t.item_id FROM machine_inbox i LEFT JOIN machine_traces t"
            " USING (agent_id, trace_id) WHERE i.merge_key IS NOT NULL"
        ).fetchall()
    )
    assert [tuple(r) for r in rows] == [(new.row_id, new.row_id)]
    # No later item gets the number again.
    assert await _added(env, agent.id, "later") == f"inbox-{new.row_id + 1}"
    # The invocation that waits for the item still gets its end.
    late = await inbox.watch(old)
    # The read ends the news: this room does not exist. The agent ends the others.
    await env.read(agent.id)
    if kind != "news":
        assert (await env.ack(agent.id, new.id))["acked"] == [new.id]
    assert waiter.done()
    assert late.done()
