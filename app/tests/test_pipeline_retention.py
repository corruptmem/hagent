"""The retention of the pipeline rows (TASK-219).

The tests run the prune of ``pipeline/retention.py`` on a file database with
the migrations. They prove that a deleted agent loses its pipeline rows in
the background and keeps the rows of the Report, the budgets and the audit;
the age rule and the cap of the turns of live agents, with the kept turns
(running, newest, last day); the batch size and the pause; a lag check of
other database work during a prune; the answer of ``memory.read_turn`` for a
pruned turn; the setting; the database size in diagnostics and its repair
state.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import store
from hagent_app.app import AppContext
from hagent_app.chat.queries import epochs_between
from hagent_app.config import Config
from hagent_app.diagnostics import DiagnosticsComponent
from hagent_app.diagnostics.database import database_size, database_state
from hagent_app.diagnostics.loop_watch import LoopWatch
from hagent_app.http import HttpServer
from hagent_app.http.events import ChangeEvents
from hagent_app.inspection.queries import cost
from hagent_app.pipeline import retention
from hagent_app.pipeline.retention import (
    Pace,
    PipelineRetentionComponent,
    Policy,
    prune,
)
from hagent_app.pipeline.turns.history import TurnHistory
from hagent_app.settings.component import SettingsComponent
from hagent_app.settings.model import (
    DEFAULT_DATABASE_WARNING_MB,
    DEFAULT_PIPELINE_RETENTION,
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
POLICY = Policy.from_values({})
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
    await db.run(lambda c: store.delete_agent(c, agent_id, "keep"))


def add_epoch(conn: sqlite3.Connection, agent_id: str, epoch: int = 1) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO history_epochs (agent_id, epoch, created_at, reasons,"
        " agent_version, instructions_sha256, fingerprint, parts, base, state)"
        " VALUES (?, ?, ?, '[]', 1, 'x', 'f', '{}', '', '{}')",
        (agent_id, epoch, at(40)),
    )


def add_turn(  # noqa: PLR0913 - one argument for each part of a turn
    conn: sqlite3.Connection,
    agent_id: str,
    started_at: str,
    *,
    status: str = "ok",
    calls: int = 3,
    size: int = 100,
) -> str:
    """A pipeline turn with ``calls`` tool calls, one compaction, a history
    entry and its invocation row."""
    turn_id = uuid.uuid4().hex
    invocation = f"inv-{turn_id}"
    conn.execute(
        "INSERT INTO invocations (id, agent_id, queue_key, source, source_key,"
        " dry_run, request, created_at, status, path, turn_id)"
        " VALUES (?, ?, ?, 'event', 'event', 0, '{}', ?, 'ok', 'agent_turn', ?)",
        (invocation, agent_id, agent_id, started_at, turn_id),
    )
    conn.execute(
        "INSERT INTO turns (id, agent_id, agent_version, invocation_id, source,"
        " source_key, dry_run, started_at, status, input, instructions_sha256,"
        " prompt, messages) VALUES (?, ?, 1, ?, 'event', 'event', 0, ?, ?, '{}',"
        " 'x', 'p', ?)",
        (turn_id, agent_id, invocation, started_at, status, "m" * size),
    )
    for seq in range(calls):
        conn.execute(
            "INSERT INTO turn_tool_calls (turn_id, seq, created_at, tool,"
            " arguments, ok, result, result_chars, cut)"
            " VALUES (?, ?, ?, 'ha.get_state', '{}', 1, ?, 1, 0)",
            (turn_id, seq + 1, started_at, "r" * size),
        )
    conn.execute(
        "INSERT INTO turn_compactions (turn_id, created_at, kind, detail)"
        " VALUES (?, ?, 'in_turn', '{}')",
        (turn_id, started_at),
    )
    add_epoch(conn, agent_id)
    seq = int(
        conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM history_entries WHERE agent_id = ?",
            (agent_id,),
        ).fetchone()[0]
    )
    conn.execute(
        "INSERT INTO history_entries (agent_id, seq, epoch, created_at, kind,"
        " turn_id, text) VALUES (?, ?, 1, ?, 'turn', ?, 'did a thing')",
        (agent_id, seq, started_at, turn_id),
    )
    return turn_id


def add_other_rows(conn: sqlite3.Connection, agent_id: str, n: int = 3) -> None:
    """The other pipeline rows of an agent: records, a backtest with cases,
    trials, output writes and history passages; and the rows that stay:
    a provider call and an audit row."""
    rule_id = f"rule-{agent_id}"
    conn.execute(
        "INSERT INTO rules (id, agent_id, position, state, current_version,"
        " latest_version, created_at, updated_at)"
        " VALUES (?, ?, 0, 'active', 1, 1, ?, ?)",
        (rule_id, agent_id, at(5), at(5)),
    )
    backtest = f"bt-{agent_id}"
    conn.execute(
        "INSERT INTO rule_backtests (id, agent_id, rule_id, version, agent_version,"
        " status, started_at, since, until) VALUES (?, ?, ?, 1, 1, 'ok', ?, ?, ?)",
        (backtest, agent_id, rule_id, at(5), at(10), at(5)),
    )
    for i in range(n):
        conn.execute(
            "INSERT INTO invocation_records (invocation_id, agent_id, source_key,"
            " created_at, inputs, states) VALUES (?, ?, 'event', ?, '{}', '{}')",
            (f"rec-{agent_id}-{i}", agent_id, at(1)),
        )
        conn.execute(
            "INSERT INTO rule_backtest_cases (backtest_id, seq, invocation_id,"
            " invocation_at, outcome) VALUES (?, ?, 'x', ?, 'agreed')",
            (backtest, i + 1, at(6)),
        )
        conn.execute(
            "INSERT INTO rule_trials (id, agent_id, rule_id, version, invocation_id,"
            " created_at, status) VALUES (?, ?, ?, 1, 'x', ?, 'agreed')",
            (f"trial-{agent_id}-{i}", agent_id, rule_id, at(1)),
        )
        conn.execute(
            "INSERT INTO output_writes (agent_id, key, written_at, shadow, changed)"
            " VALUES (?, 'k', ?, 0, 1)",
            (agent_id, at(1)),
        )
        for collection in ("history", "conversation"):
            conn.execute(
                "INSERT INTO search_passages (collection, agent_id, source_id, text,"
                " content_hash) VALUES (?, ?, ?, 'some words', 'h')",
                (collection, agent_id, f"s{i}"),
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


TABLES = (
    "turns",
    "turn_tool_calls",
    "turn_compactions",
    "history_entries",
    "history_epochs",
    "invocation_records",
    "rule_backtests",
    "rule_backtest_cases",
    "rule_trials",
    "output_writes",
    "search_passages",
)
KEPT = ("invocations", "provider_calls", "tool_audit", "agents", "agent_versions")


def rows_of(conn: sqlite3.Connection, agent_id: str) -> dict[str, int]:
    """The count of rows of the agent in each table."""
    out: dict[str, int] = {}
    for table in (*TABLES, *KEPT):
        if table in {"turn_tool_calls", "turn_compactions"}:
            sql = (
                f"SELECT COUNT(*) FROM {table} WHERE turn_id IN"  # noqa: S608 - fixed names
                " (SELECT id FROM turns WHERE agent_id = ?)"
            )
        elif table == "rule_backtest_cases":
            sql = (
                "SELECT COUNT(*) FROM rule_backtest_cases WHERE backtest_id IN"
                " (SELECT id FROM rule_backtests WHERE agent_id = ?)"
            )
        elif table == "agents":
            sql = "SELECT COUNT(*) FROM agents WHERE id = ?"
        else:
            sql = f"SELECT COUNT(*) FROM {table} WHERE agent_id = ?"  # noqa: S608 - fixed names
        out[table] = int(conn.execute(sql, (agent_id,)).fetchone()[0])
    return out


def count(conn: sqlite3.Connection, sql: str, *args: Any) -> int:
    return int(conn.execute(sql, args).fetchone()[0])


# ------------------------------------------------------- deleted agents


async def test_a_deleted_agent_loses_its_pipeline_rows(db: Database) -> None:
    gone = await make_agent(db, "Gone")
    live = await make_agent(db, "Live")

    def fill(conn: sqlite3.Connection) -> None:
        for agent_id in (gone, live):
            for hours in (1, 2, 3):
                add_turn(conn, agent_id, at(hours / 24))
            add_other_rows(conn, agent_id)

    await db.run(fill)
    await delete_agent(db, gone)
    # The delete itself leaves the pipeline rows to the background prune.
    before_prune = await db.run(lambda c: rows_of(c, gone))
    assert before_prune["turns"] == 3
    assert before_prune["output_writes"] == 3

    report = await prune(db, POLICY, NOW, pause=0)

    after = await db.run(lambda c: rows_of(c, gone))
    for table in TABLES:
        assert after[table] == 0, table
    # The rows of the Report, the budgets and the audit stay.
    assert after["invocations"] == 3
    assert after["provider_calls"] == 1
    assert after["tool_audit"] == 1
    assert after["agents"] == 1
    assert after["agent_versions"] == 1
    assert report.deleted["turns"] == 3
    assert report.deleted["turn_tool_calls"] == 9
    assert report.deleted["history_epochs"] == 1
    assert report.deleted["search_passages"] == 6
    assert report.done_agents == [gone]
    # The live agent keeps each row: its turns are young.
    kept = await db.run(lambda c: rows_of(c, live))
    assert kept == before_prune | {"agents": 1}
    done = await db.run(
        lambda c: c.execute(
            "SELECT done_at FROM pipeline_prune WHERE agent_id = ?", (gone,)
        ).fetchone()[0]
    )
    assert done == NOW.isoformat()
    # A later prune skips the finished agent.
    again = await prune(db, POLICY, NOW, pause=0)
    assert again.total == 0
    assert again.done_agents == []


async def test_a_running_turn_of_a_deleted_agent_waits(db: Database) -> None:
    gone = await make_agent(db, "Gone")
    running = await db.run(lambda c: add_turn(c, gone, at(0.01), status="running"))
    await db.run(lambda c: add_turn(c, gone, at(0.02)))
    await delete_agent(db, gone)
    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted["turns"] == 1
    assert report.done_agents == []
    await db.run(
        lambda c: c.execute("UPDATE turns SET status = 'ok' WHERE id = ?", (running,))
    )
    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted["turns"] == 1
    assert report.done_agents == [gone]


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
            " ha, message_id, created_at, expires_at, updated_at)"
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

    report = await prune(db, POLICY, NOW, pause=0)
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


async def test_egress_records_go_after_30_days(db: Database) -> None:
    """TASK-210.39."""
    agent = await make_agent(db, "Box")

    def seed(conn: sqlite3.Connection) -> None:
        for days in (32, 29, 1):
            add_egress(conn, agent, at(days))

    await db.run(seed)
    report = await prune(db, POLICY, NOW, pause=0)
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
    report = await prune(db, POLICY, NOW, pause=0)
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
    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted["machine_inbox"] == 1
    states = await db.run(
        lambda c: c.execute("SELECT state FROM machine_inbox ORDER BY id").fetchall()
    )
    assert [r[0] for r in states] == ["acked", "acked", "queued"]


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
    report = await prune(db, POLICY, NOW, pause=0)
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


# ------------------------------------------------------------ live agents


async def test_old_turns_of_a_live_agent_go_with_their_rows(db: Database) -> None:
    agent = await make_agent(db, "A")
    old = await db.run(lambda c: add_turn(c, agent, at(40)))
    await db.run(lambda c: add_turn(c, agent, at(35), status="running"))
    young = await db.run(lambda c: add_turn(c, agent, at(2)))
    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted == {
        "turns": 1,
        "turn_tool_calls": 3,
        "turn_compactions": 1,
    }

    def check(conn: sqlite3.Connection) -> None:
        ids = {r[0] for r in conn.execute("SELECT id FROM turns")}
        assert old not in ids
        assert young in ids
        assert len(ids) == 2
        # The history entries, the epoch, the invocation rows stay.
        assert count(conn, "SELECT COUNT(*) FROM history_entries") == 3
        assert count(conn, "SELECT COUNT(*) FROM history_epochs") == 1
        assert count(conn, "SELECT COUNT(*) FROM invocations") == 3

    await db.run(check)


async def test_the_newest_turn_stays_also_when_old(db: Database) -> None:
    agent = await make_agent(db, "A")
    await db.run(lambda c: add_turn(c, agent, at(50)))
    newest = await db.run(lambda c: add_turn(c, agent, at(45)))
    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted["turns"] == 1
    ids = await db.run(lambda c: [r[0] for r in c.execute("SELECT id FROM turns")])
    assert ids == [newest]


async def test_the_cap_keeps_the_newest_turns_and_the_last_day(db: Database) -> None:
    agent = await make_agent(db, "A")
    # 15 turns over the last 10 days, 5 of them in the last day.
    days = [10 - i * 0.5 for i in range(10)] + [0.1 * (i + 1) for i in range(5)]
    await db.run(lambda c: [add_turn(c, agent, at(d), calls=0) for d in days])
    policy = Policy.from_values({"turns_per_agent": 10})
    report = await prune(db, policy, NOW, pause=0)
    assert report.deleted["turns"] == 5
    # The cap floor: a cap of 2 deletes no turn of the last day.
    policy = Policy.from_values({"turns_per_agent": 2})
    report = await prune(db, policy, NOW, pause=0)
    assert report.deleted["turns"] == 5
    left = await db.run(
        lambda c: [r[0] for r in c.execute("SELECT started_at FROM turns")]
    )
    assert len(left) == 5
    assert min(left) > at(1)


async def test_the_turn_query_reads_only_a_range_of_the_agent(db: Database) -> None:
    """The hourly prune of a live agent with no turn to delete must not read
    every turn of the agent: the query has a range on ``started_at``."""
    agent = await make_agent(db, "A")
    await db.run(
        lambda c: [add_turn(c, agent, at(0.01 * i), calls=0) for i in range(20)]
    )
    params = (agent, at(1), at(30), at(1), "", 100)
    plan = await db.run(
        lambda c: " ".join(
            str(r[3])
            for r in c.execute("EXPLAIN QUERY PLAN " + retention.TURN_BATCH_SQL, params)
        )
    )
    assert "turns_agent_started (agent_id=? AND started_at<?)" in plan
    found = await db.run(
        lambda c: c.execute(retention.TURN_BATCH_SQL, params).fetchall()
    )
    assert found == []


async def test_a_pruned_turn_answers_turn_pruned(db: Database) -> None:
    agent = await make_agent(db, "A")
    other = await make_agent(db, "B")
    old = await db.run(lambda c: add_turn(c, agent, at(40)))
    await db.run(lambda c: add_turn(c, agent, at(1)))
    history = TurnHistory(db)
    assert await history.turn_owner(old) == agent
    await prune(db, POLICY, NOW, pause=0)
    # The history entry still names the owner; the record is gone.
    assert await history.turn_owner(old) == agent
    assert await history.read_turn(agent, old) is None
    assert await history.read_turn(other, old) is None
    assert await history.turn_owner(uuid.uuid4().hex) is None


async def test_the_report_and_the_chat_epochs_stay_correct(db: Database) -> None:
    """The age rule keeps the cost report (the provider calls and the runs
    stay) and the epoch markers of the chat (their time falls back to the
    epoch row)."""
    agent = await make_agent(db, "A")

    def fill(conn: sqlite3.Connection) -> None:
        for days in (40, 35, 1):
            turn_id = add_turn(conn, agent, at(days))
            conn.execute(
                "INSERT INTO provider_calls (started_at, finished_at, budget_day,"
                " agent_id, provider, call_type, model, status, cost_pusd,"
                " cost_source, invocation_id) VALUES (?, ?, ?, ?, 'p', 'chat',"
                " 'm', 'ok', 1000000, 'price_table', ?)",
                (at(days), at(days), at(days)[:10], agent, f"inv-{turn_id}"),
            )

    await db.run(fill)
    since = (NOW - timedelta(days=366)).date().isoformat()
    before_cost = await db.run(lambda c: cost(c, since, agent))
    before_epochs = await db.run(lambda c: epochs_between(c, agent, None, None))
    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted["turns"] == 2
    assert await db.run(lambda c: cost(c, since, agent)) == before_cost
    after_epochs = await db.run(lambda c: epochs_between(c, agent, None, None))
    assert [e["epoch"] for e in after_epochs] == [e["epoch"] for e in before_epochs]
    assert after_epochs[0]["anchor"] == at(40)


# ------------------------------------------------------- batch and pace


def test_the_pace_halves_after_a_slow_batch_and_doubles_after_a_fast_one() -> None:
    pace = Pace(8, 1, 64)
    pace.adapt(retention.TARGET_BATCH_MS * 2)
    assert pace.size == 4
    pace.adapt(retention.TARGET_BATCH_MS * 2)
    pace.adapt(retention.TARGET_BATCH_MS * 2)
    pace.adapt(retention.TARGET_BATCH_MS * 2)
    assert pace.size == 1
    pace.adapt(retention.TARGET_BATCH_MS / 2)
    assert pace.size == 1
    for _ in range(10):
        pace.adapt(0)
    assert pace.size == 64


async def test_each_batch_takes_at_most_the_batch_size(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A fixed size: a slow host must not halve it (the pace test checks
    # the adaptation).
    monkeypatch.setattr(retention, "TURN_BATCH", 3)
    monkeypatch.setattr(retention, "MIN_TURN_BATCH", 3)
    monkeypatch.setattr(retention, "MAX_TURN_BATCH", 3)
    gone = await make_agent(db, "Gone")
    await db.run(lambda c: [add_turn(c, gone, at(1 + i / 100)) for i in range(10)])
    await delete_agent(db, gone)
    sizes: list[int] = []
    real = retention.prune_turn_batch

    def spy(conn: sqlite3.Connection, agent_id: str, **kwargs: Any) -> dict[str, int]:
        sizes.append(kwargs["limit"])
        found = real(conn, agent_id, **kwargs)
        assert found.get("turns", 0) <= kwargs["limit"]
        return found

    monkeypatch.setattr(retention, "prune_turn_batch", spy)
    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted["turns"] == 10
    # 10 turns in batches of 3: 4 batches, and one that finds none.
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
    await db.run(lambda c: [add_turn(c, gone, at(1)) for _ in range(3)])
    await delete_agent(db, gone)
    monkeypatch.setattr("hagent_app.pipeline.retention.asyncio.sleep", fake_sleep)
    report = await prune(db, POLICY, NOW, pause=0.01)
    assert len(sleeps) == report.batches
    assert min(sleeps) >= 0.01
    assert max(sleeps) >= report.max_batch_ms / 1000 - 1e-9


async def test_other_database_work_waits_at_most_one_batch(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lag check, by order and not by wall time: while a prune deletes
    about 30 MB of turns, a query on the database waits for at most one batch,
    and the prune does not run on the event loop.

    The database runs one call at a time, in the order of the calls. A probe
    notes the count of finished batches when it asks for the database, and
    again when its query runs."""
    gone = await make_agent(db, "Gone")
    live = await make_agent(db, "Live")

    def fill(conn: sqlite3.Connection) -> None:
        for i in range(300):
            add_turn(conn, gone, at(1 + i / 1000), calls=4, size=20_000)

    await db.run(fill)
    await delete_agent(db, gone)
    here = threading.get_ident()
    batches: list[int] = []
    on_loop: list[bool] = []
    real_batch = retention.prune_turn_batch

    def counted(conn: sqlite3.Connection, **kwargs: Any) -> dict[str, int]:
        on_loop.append(threading.get_ident() == here)
        counts = real_batch(conn, **kwargs)
        batches.append(counts.get("turns", 0))
        return counts

    monkeypatch.setattr(retention, "prune_turn_batch", counted)
    # For each query: the finished batches when it asked and when it ran.
    asks: list[tuple[int, int]] = []
    done = asyncio.Event()

    def query(conn: sqlite3.Connection) -> int:
        conn.execute(
            "SELECT COUNT(*) FROM turns WHERE agent_id = ?", (live,)
        ).fetchone()
        return len(batches)

    async def probe() -> None:
        while not done.is_set():
            asked = len(batches)
            asks.append((asked, await db.run(query)))
            await asyncio.sleep(0.005)

    task = asyncio.create_task(probe())
    report = await prune(db, POLICY, NOW)
    done.set()
    await task
    assert report.deleted["turns"] == 300
    assert report.batches > 10
    # One batch holds a bounded number of turns.
    assert max(batches) <= retention.MAX_TURN_BATCH
    # A query waits for at most one batch (and its own run).
    assert max(ran - asked for asked, ran in asks) <= 1
    # The queries ran between the batches, not only before or after the prune.
    assert len({ran for _, ran in asks}) >= 3
    # The prune runs on the database thread: the event loop stays free.
    assert not any(on_loop)


# ------------------------------------------------------------ component


async def test_the_delete_of_an_agent_starts_a_prune(tmp_path: Path) -> None:
    config = Config(ha_url="http://ha.invalid", ha_token="t", data_dir=tmp_path)  # noqa: S106 - a fake token
    db = await Database.open(tmp_path / "hagent.db")
    events = ChangeEvents()
    ctx = AppContext(config, db, None, None, "test")  # type: ignore[arg-type]
    component = PipelineRetentionComponent(
        dict,
        events=events,
        clock=lambda: NOW,
        first_delay=3600,
        delete_delay=0,
    )
    try:
        gone = await make_agent(db, "Gone")
        await db.run(lambda c: add_turn(c, gone, at(1)))
        await delete_agent(db, gone)
        await component.start(ctx)
        events.publish("agents", "updated", gone)
        await asyncio.sleep(0.05)
        assert await db.run(lambda c: count(c, "SELECT COUNT(*) FROM turns")) == 1
        events.publish("agents", "deleted", gone)
        for _ in polls():
            if await db.run(lambda c: count(c, "SELECT COUNT(*) FROM turns")) == 0:
                break
            await asyncio.sleep(0.02)
        assert await db.run(lambda c: count(c, "SELECT COUNT(*) FROM turns")) == 0
    finally:
        await component.stop()
        await db.close()


async def test_run_once_reads_the_stored_setting(tmp_path: Path) -> None:
    config = Config(ha_url="http://ha.invalid", ha_token="t", data_dir=tmp_path)  # noqa: S106 - a fake token
    db = await Database.open(tmp_path / "hagent.db")
    settings = SettingsComponent(env={})
    ctx = AppContext(config, db, None, None, "test")  # type: ignore[arg-type]
    component = PipelineRetentionComponent(
        settings.harness("pipeline").pipeline_retention, clock=lambda: NOW
    )
    try:
        await settings.start(ctx)
        await component.start(ctx)
        await component.stop()
        agent = await make_agent(db, "A")
        await db.run(lambda c: [add_turn(c, agent, at(d)) for d in (40, 20, 10, 1)])
        report = await component.run_once()
        # The default (30 days) deletes the turn of day 40 only.
        assert report.deleted["turns"] == 1
        await settings.service().update(
            {"pipeline.pipeline_retention": {"turn_days": 5}}
        )
        report = await component.run_once()
        assert report.deleted["turns"] == 2
    finally:
        await settings.stop()
        await db.close()


def test_the_settings_have_defaults_floors_and_an_operator_only_flag() -> None:
    assert "pipeline.pipeline_retention" in setting_names()
    assert "code.pipeline_retention" not in setting_names()
    assert "database_warning_mb" in setting_names()
    assert operator_only("pipeline.pipeline_retention")
    assert operator_only("database_warning_mb")
    patch = parse_patch({"pipeline.pipeline_retention": {"turn_days": 7}})
    assert patch.changes() == {
        "pipeline.pipeline_retention": {"turn_days": 7, "turns_per_agent": None}
    }
    assert parse_patch({"database_warning_mb": 0}).changes() == {
        "database_warning_mb": 0
    }
    for bad in ({"turn_days": 0}, {"turns_per_agent": 5}, {"unknown": 1}):
        with pytest.raises(SettingsPatchError):
            parse_patch({"pipeline.pipeline_retention": bad})
    with pytest.raises(SettingsPatchError):
        parse_patch({"database_warning_mb": -1})
    policy = Policy.from_values({"turn_days": 7, "turns_per_agent": None})
    assert policy.turn_days == 7
    assert policy.turns_per_agent == DEFAULT_PIPELINE_RETENTION["turns_per_agent"]
    assert SettingsComponent(env={}).database_warning_mb() == (
        DEFAULT_DATABASE_WARNING_MB
    )


# ------------------------------------------------------------ diagnostics


async def test_the_database_size_counts_the_free_pages(db: Database) -> None:
    agent = await make_agent(db, "Gone")
    await db.run(lambda c: [add_turn(c, agent, at(1), size=50_000) for _ in range(20)])
    full = await db.run(database_size)
    assert full["file_bytes"] is not None
    assert full["wal_bytes"] is not None
    assert full["used_bytes"] > 1_000_000
    await delete_agent(db, agent)
    await prune(db, POLICY, NOW, pause=0)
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
