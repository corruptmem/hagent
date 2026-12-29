"""The retention of the rows of deleted agents (TASK-219, TASK-255.3).

The tests run the prune of ``agents/retention.py`` on a file database with
the migrations. They prove that a deleted agent loses its rows in the
background and keeps the rows of the Report, the budgets and the audit;
the machine rows and the ended inbox items; the record windows; the batch
size and the pause; the start of a prune at the delete of an agent; the
database size in diagnostics and its repair state.

TASK-255.3 removed the pipeline harness: its turns, history and rules, and
the setting ``pipeline_retention``. Their cases went with them.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import retention, store
from hagent_app.agents.retention import AgentRetentionComponent, prune
from hagent_app.app import AppContext
from hagent_app.common.pace import TARGET_BATCH_MS, Pace
from hagent_app.config import Config
from hagent_app.diagnostics import DiagnosticsComponent
from hagent_app.diagnostics.database import database_size, database_state
from hagent_app.diagnostics.loop_watch import LoopWatch
from hagent_app.http import HttpServer
from hagent_app.http.events import ChangeEvents
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine.inbox import Inbox, event_of
from hagent_app.settings.component import SettingsComponent
from hagent_app.settings.model import (
    DEFAULT_DATABASE_WARNING_MB,
    SettingsPatchError,
    operator_only,
    parse_patch,
    setting_names,
)
from hagent_app.storage import Database
from hagent_app.storage.migrate import migrate
from helpers.agents import definition
from helpers.migrations import before
from helpers.wait import polls

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
MIGRATION = 20261209091407


def at(days: float) -> str:
    """The time ``days`` before ``NOW``, in the form of the writers."""
    return (NOW - timedelta(days=days)).isoformat()


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    value = await Database.open(tmp_path / "hagent.db")
    try:
        yield value
    finally:
        await value.close()


async def make_agent(db: Database, name: str) -> str:
    def run(conn: sqlite3.Connection) -> str:
        data = definition(name=name)
        return store.create_agent(conn, store.parse_definition(json.dumps(data))).id

    return await db.run(run)


async def delete_agent(db: Database, agent_id: str) -> None:
    await db.run(lambda c: store.delete_agent(c, agent_id))


def add_writes(conn: sqlite3.Connection, agent_id: str, n: int) -> None:
    """``n`` output writes of the agent."""
    for _ in range(n):
        conn.execute(
            "INSERT INTO output_writes (agent_id, key, written_at, shadow, changed)"
            " VALUES (?, 'k', ?, 0, 1)",
            (agent_id, at(1)),
        )


def add_rows(conn: sqlite3.Connection, agent_id: str, n: int = 3) -> None:
    """The rows that the prune deletes: invocation records, output writes
    and history passages; and the rows that stay: an invocation, a provider
    call and an audit row."""
    conn.execute(
        "INSERT INTO invocations (id, agent_id, queue_key, source, source_key,"
        " dry_run, request, created_at, status, path)"
        " VALUES (?, ?, ?, 'event', 'event', 0, '{}', ?, 'ok', 'agent_turn')",
        (f"inv-{agent_id}", agent_id, agent_id, at(1)),
    )
    add_writes(conn, agent_id, n)
    for i in range(n):
        conn.execute(
            "INSERT INTO invocation_records (invocation_id, agent_id, source_key,"
            " created_at, inputs, states) VALUES (?, ?, 'event', ?, '{}', '{}')",
            (f"rec-{agent_id}-{i}", agent_id, at(1)),
        )
    conn.execute(
        "INSERT INTO provider_calls (started_at, finished_at, budget_day, agent_id,"
        " provider, call_type, model, status, cost_source, cost_pusd)"
        " VALUES (?, ?, '2026-12-08', ?, 'openrouter', 'chat', 'm', 'ok',"
        " 'price_table', 1000)",
        (at(1), at(1), agent_id),
    )
    conn.execute(
        "INSERT INTO tool_audit (created_at, agent_id, agent_version, invocation_id,"
        " tool, level, request, decision, status) VALUES (?, ?, 1, 'inv', 'ha.call',"
        " 'control', '{}', 'allowed', 'ok')",
        (at(1), agent_id),
    )


TABLES = ("invocation_records", "output_writes")
KEPT = ("invocations", "provider_calls", "tool_audit", "agents", "agent_versions")


def rows_of(conn: sqlite3.Connection, agent_id: str) -> dict[str, int]:
    """The count of rows of the agent in each table."""
    out: dict[str, int] = {}
    for table in (*TABLES, *KEPT):
        column = "id" if table == "agents" else "agent_id"
        sql = f"SELECT COUNT(*) FROM {table} WHERE {column} = ?"  # noqa: S608 - fixed names
        out[table] = int(conn.execute(sql, (agent_id,)).fetchone()[0])
    return out


def count(conn: sqlite3.Connection, sql: str, *args: Any) -> int:
    return int(conn.execute(sql, args).fetchone()[0])


# ------------------------------------------------------- deleted agents


async def test_a_deleted_agent_loses_its_rows(db: Database) -> None:
    gone = await make_agent(db, "Gone")
    live = await make_agent(db, "Live")
    for agent_id in (gone, live):
        await db.run(partial(add_rows, agent_id=agent_id))
    await delete_agent(db, gone)
    # The delete itself leaves the rows to the background prune.
    before_prune = await db.run(lambda c: rows_of(c, gone))
    assert before_prune["output_writes"] == 3

    report = await prune(db, NOW, pause=0)

    after = await db.run(lambda c: rows_of(c, gone))
    for table in TABLES:
        assert after[table] == 0, table
    # The rows of the Report, the budgets and the audit stay.
    assert after["invocations"] == 1
    assert after["provider_calls"] == 1
    assert after["tool_audit"] == 1
    assert after["agents"] == 1
    assert after["agent_versions"] == 1
    assert report.deleted["output_writes"] == 3
    assert report.done_agents == [gone]
    # The live agent keeps each row.
    kept = await db.run(lambda c: rows_of(c, live))
    assert kept == before_prune | {"agents": 1}
    done = await db.run(
        lambda c: c.execute(
            "SELECT done_at FROM pipeline_prune WHERE agent_id = ?", (gone,)
        ).fetchone()[0]
    )
    assert done == NOW.isoformat()
    # A later prune skips the finished agent.
    again = await prune(db, NOW, pause=0)
    assert again.total == 0
    assert again.done_agents == []


def add_inbox_item(
    conn: sqlite3.Connection,
    agent_id: str,
    *,
    ended: str | None = None,
    kind: str = "wake",
) -> None:
    state = "queued" if ended is None else "acked"
    conn.execute(
        "INSERT INTO machine_inbox (agent_id, kind, cause, cause_text, state,"
        " attempt, trace_id, span_id, data, created_at, updated_at, ended_at)"
        " VALUES (?, ?, 'app', 'x', ?, 0, 't', 's', '{}', ?, ?, ?)",
        (agent_id, kind, state, at(40), at(40), ended),
    )


def add_state(conn: sqlite3.Connection, agent_id: str, when: str) -> None:
    conn.execute(
        "INSERT INTO machine_states (agent_id, kind, cause, reason, at)"
        " VALUES (?, 'stop', 'app', 'x', ?)",
        (agent_id, when),
    )


def add_egress(conn: sqlite3.Connection, agent_id: str, when: str) -> None:
    conn.execute(
        "INSERT INTO machine_egress (agent_id, at, result, refused, sent, received)"
        " VALUES (?, ?, 'allowed', 0, 1, 1)",
        (agent_id, when),
    )
    conn.execute(
        "INSERT INTO machine_egress_days VALUES (?, ?, 1, 1)", (agent_id, when[:10])
    )


def _rows(conn: sqlite3.Connection, query: str) -> list[str]:
    return [r[0] for r in conn.execute(query).fetchall()]


async def test_the_machine_rows_of_a_deleted_agent_go(db: Database) -> None:
    """S3 (TASK-210.16): the inbox, the options and the requests of a
    deleted machine agent go. The rows of a live agent stay."""
    gone = await make_agent(db, "Gone")
    live = await make_agent(db, "Live")

    def seed(conn: sqlite3.Connection, agent_id: str) -> None:
        add_inbox_item(conn, agent_id)
        conn.execute(
            "INSERT INTO machine_options (agent_id, options, version,"
            " updated_at) VALUES (?, '[]', 1, ?)",
            (agent_id, at(0.01)),
        )
        conn.execute(
            "INSERT INTO machine_requests (id, agent_id, kind, state, reason,"
            " access, message_id, created_at, expires_at, updated_at)"
            " VALUES (?, ?, 'ha_scope', 'open', 'x', '{}', 'm', ?, ?, ?)",
            (agent_id, agent_id, at(1), at(0), at(1)),
        )
        conn.execute("INSERT INTO machine_wake_marks VALUES (?, 2)", (agent_id,))
        add_state(conn, agent_id, at(1))
        conn.execute(
            "INSERT INTO machine_state_marks VALUES (?, 1, NULL, 0, 0, ?)",
            (agent_id, at(1)),
        )
        add_egress(conn, agent_id, at(1))
        conn.execute("INSERT INTO machine_holds VALUES (?, ?)", (agent_id, at(1)))
        conn.execute(
            "INSERT INTO machine_steps VALUES (?, 'stop', ?)", (agent_id, at(1))
        )

    for agent_id in (gone, live):
        await db.run(partial(seed, agent_id=agent_id))
    await delete_agent(db, gone)

    def count(conn: sqlite3.Connection, agent_id: str) -> tuple[int, int]:
        return (
            conn.execute(
                "SELECT COUNT(*) FROM machine_inbox WHERE agent_id = ?", (agent_id,)
            ).fetchone()[0],
            conn.execute(
                "SELECT COUNT(*) FROM machine_options WHERE agent_id = ?",
                (agent_id,),
            ).fetchone()[0],
        )

    report = await prune(db, NOW, pause=0)
    assert report.done_agents == [gone]
    assert await db.run(lambda c: count(c, gone)) == (0, 0)
    assert await db.run(lambda c: count(c, live)) == (1, 1)
    requests = await db.run(
        lambda c: c.execute("SELECT agent_id FROM machine_requests").fetchall()
    )
    assert [r[0] for r in requests] == [live]
    marks = await db.run(
        lambda c: c.execute("SELECT agent_id FROM machine_wake_marks").fetchall()
    )
    assert [r[0] for r in marks] == [live]
    for query in (
        "SELECT agent_id FROM machine_states",
        "SELECT agent_id FROM machine_state_marks",
        "SELECT agent_id FROM machine_holds",
        "SELECT agent_id FROM machine_steps",
        "SELECT agent_id FROM machine_egress",
        "SELECT agent_id FROM machine_egress_days",
    ):
        rows = await db.run(partial(_rows, query=query))
        assert rows == [live], query


def add_body(conn: sqlite3.Connection, agent_id: str, when: str) -> None:
    n = conn.execute("SELECT COUNT(*) FROM machine_call_bodies").fetchone()[0]
    conn.execute(
        "INSERT INTO machine_call_bodies (ref, side, agent_id, sender_id, at, size,"
        " body) VALUES (?, 'request', ?, 's', ?, 1, 'x')",
        (f"call:{n}", agent_id, when),
    )
    conn.execute(
        "INSERT INTO machine_call_reads (agent_id, sender_id, method, path, at,"
        " count, status) VALUES (?, 's', 'GET', ?, ?, 1, 200)",
        (agent_id, f"/tasks/{n}", when),
    )
    conn.execute(
        "INSERT INTO machine_api_calls (id, agent_id, sender_id, port, at, method,"
        " path, status) VALUES (?, ?, 's', 'data', ?, 'GET', '/', 200)",
        (f"{n}", agent_id, when),
    )


async def test_the_content_of_agent_calls_goes(db: Database) -> None:
    """TASK-268.1: after 30 days, and with its agent."""
    gone, live = await make_agent(db, "Gone"), await make_agent(db, "Live")

    def seed(conn: sqlite3.Connection) -> None:
        for days in (32, 29, 1):
            add_body(conn, live, at(days))
        # More than one batch.
        for _ in range(retention.BODY_BATCH + 10):
            add_body(conn, gone, at(1))

    await db.run(seed)
    await delete_agent(db, gone)
    await prune(db, NOW, pause=0)
    for table in ("machine_call_bodies", "machine_call_reads", "machine_api_calls"):
        query = f"SELECT agent_id || at FROM {table} ORDER BY at"  # noqa: S608
        rows = await db.run(partial(_rows, query=query))
        assert rows == [live + at(29), live + at(1)], table


async def test_the_reads_of_a_chat_go_with_its_agent(db: Database) -> None:
    """TASK-267.3."""
    gone, live = await make_agent(db, "Gone"), await make_agent(db, "Live")

    def seed(conn: sqlite3.Connection) -> None:
        for agent in (gone, live):
            for n in range(2):
                conn.execute(
                    "INSERT INTO machine_chat_order (agent_id, message_id, at)"
                    " VALUES (?, ?, ?)",
                    (agent, f"{agent}-{n}", at(1)),
                )
            conn.execute(
                "INSERT INTO machine_chat_reads VALUES (?, 'person', 1)", (agent,)
            )
        # The chat retention deleted the post of the other message.
        conn.execute(
            "INSERT INTO code_chat_posts (id, agent_id, origin, text, created_at)"
            " VALUES (?, ?, 'code', 'x', ?)",
            (f"{live}-1", live, at(1)),
        )

    await db.run(seed)
    await delete_agent(db, gone)
    await prune(db, NOW, pause=0)
    rows = await db.run(partial(_rows, query="SELECT agent_id FROM machine_chat_reads"))
    assert rows == [live]
    rows = await db.run(
        partial(_rows, query="SELECT message_id FROM machine_chat_order")
    )
    assert rows == [f"{live}-1"]


async def test_egress_records_go_after_30_days(db: Database) -> None:
    """TASK-210.39."""
    agent = await make_agent(db, "Box")

    def seed(conn: sqlite3.Connection) -> None:
        for days in (32, 29, 1):
            add_egress(conn, agent, at(days))

    await db.run(seed)
    report = await prune(db, NOW, pause=0)
    assert report.deleted["machine_egress"] == 1
    assert report.deleted["machine_egress_days"] == 1
    left = await db.run(
        partial(_rows, query="SELECT at FROM machine_egress ORDER BY at")
    )
    assert left == [at(29), at(1)]


async def test_state_records_go_after_30_days(db: Database) -> None:
    """TASK-210.9: a state record goes with the other machine records. The
    mark and the hold are the present state, so they stay."""
    agent = await make_agent(db, "Box")

    def seed(conn: sqlite3.Connection) -> None:
        for days in (31, 29, 1):
            add_state(conn, agent, at(days))
        conn.execute(
            "INSERT INTO machine_state_marks VALUES (?, 0, NULL, 0, 0, ?)",
            (agent, at(90)),
        )
        conn.execute("INSERT INTO machine_holds VALUES (?, ?)", (agent, at(90)))

    await db.run(seed)
    report = await prune(db, NOW, pause=0)
    assert report.deleted["machine_states"] == 1
    left = await db.run(
        lambda c: c.execute("SELECT at FROM machine_states ORDER BY at").fetchall()
    )
    assert [r[0] for r in left] == [at(29), at(1)]
    kept = await db.run(
        lambda c: c.execute(
            "SELECT (SELECT COUNT(*) FROM machine_state_marks),"
            " (SELECT COUNT(*) FROM machine_holds)"
        ).fetchone()
    )
    assert tuple(kept) == (1, 1)


async def test_ended_inbox_items_go_after_30_days(db: Database) -> None:
    """An ended inbox item goes ``INBOX_DAYS`` after its end. A waiting
    item stays, and an operator message stays for the chat."""
    agent = await make_agent(db, "Box")
    await db.run(lambda c: add_inbox_item(c, agent, ended=at(31)))
    await db.run(lambda c: add_inbox_item(c, agent, ended=at(31), kind="message"))
    await db.run(lambda c: add_inbox_item(c, agent, ended=at(29)))
    await db.run(lambda c: add_inbox_item(c, agent))
    report = await prune(db, NOW, pause=0)
    assert report.deleted["machine_inbox"] == 1
    states = await db.run(
        lambda c: c.execute("SELECT state FROM machine_inbox ORDER BY id").fetchall()
    )
    assert [r[0] for r in states] == ["acked", "acked", "queued"]


async def test_the_key_of_an_event_lives_as_long_as_its_item(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-266.1: an acked event of a named inbox has no trace row. It still
    goes ``INBOX_DAYS`` after its end, and then its key is free. The record of
    a refused add goes too."""
    agent = await make_agent(db, "Service")
    event = event_of({"name": "x", "inbox": "sensors", "key": "k"})
    then = NOW - timedelta(days=31)
    inbox = Inbox(db)
    inbox.now = lambda: then
    first = await inbox.add_event(agent, event)
    page = await inbox.read(agent, wait=0, limit=1, lease=60, inbox="sensors")
    await inbox.ack(agent, [i.id for i in page.items])
    with monkeypatch.context() as patch:
        patch.setattr(inbox_rows, "MAX_WAITING_ITEMS", 0)
        with pytest.raises(inbox_rows.InboxError):
            await inbox.add_event(agent, event_of({"name": "y"}))
    counts = (
        "SELECT (SELECT COUNT(*) FROM machine_traces),"
        " (SELECT COUNT(*) FROM machine_inbox_drops)"
    )
    assert tuple(await db.run(lambda c: c.execute(counts).fetchone())) == (0, 1)
    assert (await inbox.add_event(agent, event)).id == first.id
    report = await prune(db, NOW, pause=0)
    assert report.deleted["machine_inbox"] == 1
    assert report.deleted["machine_inbox_drops"] == 1
    again = await inbox.add_event(agent, event)
    assert (again.created, again.id != first.id) == (True, True)


async def test_the_records_go_in_windows(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """invocation_records has no index on agent_id: the prune reads it in
    rowid windows of their own size, one pass for all deleted agents, and
    keeps its place in ``records_next``."""
    for name in ("WINDOW_ROWS", "MIN_WINDOW_ROWS", "MAX_WINDOW_ROWS"):
        monkeypatch.setattr(retention, name, 6)
    gone = await make_agent(db, "Gone")
    other = await make_agent(db, "Other")
    live = await make_agent(db, "Live")

    def fill(conn: sqlite3.Connection) -> None:
        for i in range(10):
            for agent_id in (gone, other, live):
                conn.execute(
                    "INSERT INTO invocation_records (invocation_id, agent_id,"
                    " source_key, created_at, inputs, states)"
                    " VALUES (?, ?, 'event', ?, '{}', '{}')",
                    (f"{agent_id}-{i}", agent_id, at(1)),
                )

    await db.run(fill)
    await delete_agent(db, gone)
    await delete_agent(db, other)
    windows: list[int] = []
    real = retention.prune_record_window

    def spy(conn: sqlite3.Connection, **kwargs: Any) -> dict[str, int]:
        windows.append(kwargs["limit"])
        return real(conn, **kwargs)

    monkeypatch.setattr(retention, "prune_record_window", spy)
    report = await prune(db, NOW, pause=0)
    assert report.deleted["invocation_records"] == 20
    # 30 rows in windows of 6 rows: one pass of 5 full windows and one empty
    # read for both agents.
    assert windows == [6] * 6
    left = await db.run(
        lambda c: count(
            c, "SELECT COUNT(*) FROM invocation_records WHERE agent_id = ?", live
        )
    )
    assert left == 10
    state = await db.run(
        lambda c: c.execute(
            "SELECT records_next FROM pipeline_prune WHERE agent_id = ?", (gone,)
        ).fetchone()[0]
    )
    assert state == 31


async def test_the_migration_adds_the_agents_deleted_before_it(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "hagent.db", autocommit=True)
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn, before(tmp_path, MIGRATION))
    conn.row_factory = sqlite3.Row
    # Raw rows: the code of the store needs the columns of later migrations.
    gone, at_start = "a" * 32, "2026-01-01T00:00:00+00:00"
    for ident, name, deleted in ((gone, "Gone", at_start), ("b" * 32, "Live", None)):
        conn.execute("BEGIN")
        conn.execute(
            "INSERT INTO agents (id, name, enabled, current_version, created_at,"
            " updated_at, deleted_at) VALUES (?, ?, ?, 1, ?, ?, ?)",
            (ident, name, deleted is None, at_start, at_start, deleted),
        )
        conn.execute(
            "INSERT INTO agent_versions (agent_id, version, definition, change,"
            " created_at) VALUES (?, 1, ?, 'create', ?)",
            (ident, json.dumps(definition(name=name)), at_start),
        )
        conn.execute("COMMIT")
    migrate(conn)
    rows = conn.execute("SELECT agent_id, records_next, done_at FROM pipeline_prune")
    assert [tuple(r) for r in rows] == [(gone, 0, None)]
    conn.close()


# ------------------------------------------------------- batch and pace


def test_the_pace_halves_after_a_slow_batch_and_doubles_after_a_fast_one() -> None:
    pace = Pace(8, 1, 64)
    pace.adapt(TARGET_BATCH_MS * 2)
    assert pace.size == 4
    pace.adapt(TARGET_BATCH_MS * 2)
    pace.adapt(TARGET_BATCH_MS * 2)
    pace.adapt(TARGET_BATCH_MS * 2)
    assert pace.size == 1
    pace.adapt(TARGET_BATCH_MS / 2)
    assert pace.size == 1
    for _ in range(10):
        pace.adapt(0)
    assert pace.size == 64


async def test_each_batch_takes_at_most_the_batch_size(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A fixed size: a slow host must not halve it (the pace test checks
    # the adaptation).
    monkeypatch.setattr(retention, "ROW_BATCH", 3)
    monkeypatch.setattr(retention, "MIN_ROW_BATCH", 3)
    monkeypatch.setattr(retention, "MAX_ROW_BATCH", 3)
    gone = await make_agent(db, "Gone")
    await db.run(lambda c: add_writes(c, gone, 10))
    await delete_agent(db, gone)
    sizes: list[int] = []
    real = retention.prune_output_batch

    def spy(conn: sqlite3.Connection, agent_id: str, **kwargs: Any) -> dict[str, int]:
        sizes.append(kwargs["limit"])
        found = real(conn, agent_id, **kwargs)
        assert found["output_writes"] <= kwargs["limit"]
        return found

    monkeypatch.setattr(retention, "prune_output_batch", spy)
    report = await prune(db, NOW, pause=0)
    assert report.deleted["output_writes"] == 10
    # 10 writes in batches of 3: 4 batches, and one that finds none.
    assert sizes == [3, 3, 3, 3, 3]


async def test_the_pause_is_at_least_the_batch_time(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []
    real_sleep = asyncio.sleep

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        await real_sleep(0)

    gone = await make_agent(db, "Gone")
    await db.run(lambda c: add_writes(c, gone, 3))
    await delete_agent(db, gone)
    monkeypatch.setattr("hagent_app.agents.retention.asyncio.sleep", fake_sleep)
    report = await prune(db, NOW, pause=0.01)
    assert len(sleeps) == report.batches
    assert min(sleeps) >= 0.01
    assert max(sleeps) >= report.max_batch_ms / 1000 - 1e-9


# ------------------------------------------------------------ component


async def test_the_delete_of_an_agent_starts_a_prune(tmp_path: Path) -> None:
    config = Config(ha_url="http://ha.invalid", ha_token="t", data_dir=tmp_path)  # noqa: S106 - a fake token
    db = await Database.open(tmp_path / "hagent.db")
    events = ChangeEvents()
    ctx = AppContext(config, db, None, None, "test")  # type: ignore[arg-type]
    component = AgentRetentionComponent(
        events=events, clock=lambda: NOW, first_delay=3600, delete_delay=0
    )
    writes = "SELECT COUNT(*) FROM output_writes"
    try:
        gone = await make_agent(db, "Gone")
        await db.run(lambda c: add_writes(c, gone, 1))
        await delete_agent(db, gone)
        await component.start(ctx)
        events.publish("agents", "updated", gone)
        await asyncio.sleep(0.05)
        assert await db.run(lambda c: count(c, writes)) == 1
        events.publish("agents", "deleted", gone)
        for _ in polls():
            if await db.run(lambda c: count(c, writes)) == 0:
                break
            await asyncio.sleep(0.02)
        assert await db.run(lambda c: count(c, writes)) == 0
    finally:
        await component.stop()
        await db.close()


def test_the_pipeline_retention_setting_is_gone() -> None:
    assert "pipeline.pipeline_retention" not in setting_names()
    assert "database_warning_mb" in setting_names()
    assert operator_only("database_warning_mb")
    with pytest.raises(SettingsPatchError):
        parse_patch({"pipeline.pipeline_retention": {"turn_days": 7}})
    assert parse_patch({"database_warning_mb": 0}).changes() == {
        "database_warning_mb": 0
    }
    with pytest.raises(SettingsPatchError):
        parse_patch({"database_warning_mb": -1})
    assert SettingsComponent(env={}).database_warning_mb() == (
        DEFAULT_DATABASE_WARNING_MB
    )


# ------------------------------------------------------------ diagnostics


async def test_the_database_size_counts_the_free_pages(db: Database) -> None:
    agent = await make_agent(db, "Gone")

    def fill(conn: sqlite3.Connection) -> None:
        for i in range(20):
            conn.execute(
                "INSERT INTO invocation_records (invocation_id, agent_id,"
                " source_key, created_at, inputs, states)"
                " VALUES (?, ?, 'event', ?, ?, '{}')",
                (f"rec-{i}", agent, at(1), json.dumps("x" * 50_000)),
            )

    await db.run(fill)
    full = await db.run(database_size)
    assert full["file_bytes"] is not None
    assert full["wal_bytes"] is not None
    assert full["used_bytes"] > 1_000_000
    await delete_agent(db, agent)
    await prune(db, NOW, pause=0)
    await db.run(lambda c: c.execute("PRAGMA wal_checkpoint(TRUNCATE)"))
    pruned = await db.run(database_size)
    # The file keeps its size; the freed pages are free, not used.
    assert pruned["free_bytes"] > 1_000_000
    assert pruned["used_bytes"] < full["used_bytes"] - 1_000_000


def test_the_database_state_compares_the_used_size() -> None:
    size = {"used_bytes": 300 * 1024 * 1024, "file_bytes": 900 * 1024 * 1024}
    assert database_state(size, 200) == {
        "large": True,
        "used_mb": 300.0,
        "file_mb": 900.0,
        "threshold_mb": 200,
    }
    assert database_state(size, 400)["large"] is False
    # 0 turns the warning off.
    assert database_state(size, 0)["large"] is False
    assert database_state(None, 200)["large"] is None


async def test_diagnostics_show_the_database_size(db: Database) -> None:
    component = DiagnosticsComponent(
        watch=LoopWatch(beat_seconds=0.05, fallback_seconds=None),
        database_warning_mb=lambda: 4096,
        database_first_seconds=3600,
    )
    server = HttpServer()
    server.add_routes(component.routes())
    await component.start(AppContext(None, db, None, None, "t"))  # type: ignore[arg-type]
    # No read yet: the link sends ``large`` null.
    assert component.database_state()["large"] is None
    try:
        async with TestClient(TestServer(server.make_app())) as client:
            status = await (await client.get("/api/diagnostics")).json()
    finally:
        await component.stop()
    database = status["database"]
    assert set(database) == {
        "file_bytes",
        "wal_bytes",
        "used_bytes",
        "free_bytes",
        "page_size",
        "large",
        "warning_mb",
    }
    assert database["large"] is False
    assert database["warning_mb"] == 4096
    assert database["file_bytes"] > 0


class _SizeDb:
    """A database whose used size the test sets, in MiB."""

    def __init__(self) -> None:
        self.used_mb = 10.0

    async def run(self, fn: Any) -> Any:
        assert fn is database_size
        return {
            "file_bytes": 100 * 1024 * 1024,
            "wal_bytes": 0,
            "used_bytes": int(self.used_mb * 1024 * 1024),
            "free_bytes": 0,
            "page_size": 4096,
        }


async def test_a_large_database_raises_and_clears_the_issue() -> None:
    threshold = {"mb": 50}
    component = DiagnosticsComponent(
        watch=LoopWatch(beat_seconds=0.05, fallback_seconds=None),
        database_warning_mb=lambda: threshold["mb"],
        database_first_seconds=3600,
    )
    changes: list[dict[str, Any]] = []
    component.on_database_change = lambda: changes.append(component.database_state())
    fake = _SizeDb()
    await component.start(AppContext(None, fake, None, None, "t"))  # type: ignore[arg-type]
    try:
        # The first read always reports its state.
        await component.read_database()
        assert [c["large"] for c in changes] == [False]
        await component.read_database()
        assert len(changes) == 1
        # The used size goes above the threshold: one change.
        fake.used_mb = 60.0
        await component.read_database()
        await component.read_database()
        assert [c["large"] for c in changes] == [False, True]
        assert changes[-1] == {
            "large": True,
            "used_mb": 60.0,
            "file_mb": 100.0,
            "threshold_mb": 50,
        }
        # A prune frees pages: the issue clears.
        fake.used_mb = 20.0
        await component.read_database()
        assert [c["large"] for c in changes] == [False, True, False]
        # 0 turns the warning off.
        fake.used_mb = 60.0
        threshold["mb"] = 0
        await component.read_database()
        assert [c["large"] for c in changes] == [False, True, False]
    finally:
        await component.stop()
