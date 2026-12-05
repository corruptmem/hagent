"""Migration 20261205122555: one trigger model (TASK-160), and its revert
file.

The test builds a database at the migration before it, with the rows that
the release before TASK-160 stored: schedules (timer, cron with review,
interval), subscriptions (state, other event type), declared items of a
code agent with an ID in both kinds, and a core with a minimum wake-up.
Then it applies the migration, checks each row and that each spec passes
the trigger spec models, runs it again, and reverts it.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from hagent_app.agents import store
from hagent_app.code.agent_toml import Declarations, parse
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from hagent_app.tools.store_tools import (
    MAX_INSTRUCTIONS_CHARS,
    EventTriggerSpec,
    TimeTriggerSpec,
)
from helpers.agents import definition, old_agent

VERSION = 20261205122555
MIGRATION = "20261205122555_triggers.sql"
REVERT = (
    Path(__file__).resolve().parents[1]
    / "src/hagent_app/storage/revert/20261205122555_triggers.sql"
)
NOW = "2026-12-01T00:00:00.000000+00:00"
CODE_TOML = b"""
[[schedules]]
id = "tick"
every_seconds = 300
data = { purpose = "control" }

[[subscriptions]]
id = "tick"
kind = "state"
entities = ["sensor.room_a_temperature"]

[[subscriptions]]
id = "rooms"
kind = "state"
entities = ["sensor.room_a_temperature", "sensor.room_b_temperature"]
debounce_seconds = 30

[core]
name = "Coder"

[core.wake_up]
"""


def _db_before(tmp_path: Path) -> sqlite3.Connection:
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name.split("_")[0]) < VERSION:
            (early / item.name).write_text(item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    return conn


def _item(  # noqa: PLR0913
    conn: sqlite3.Connection,
    item_id: str,
    agent_id: str,
    kind: str,
    spec: dict[str, Any],
    *,
    declared_id: str | None = None,
    run_at: str | None = None,
    enabled: int = 1,
) -> None:
    conn.execute(
        "INSERT INTO scheduler_items (id, agent_id, kind, spec, enabled, run_at, "
        "created_at, updated_at, declared_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            item_id,
            agent_id,
            kind,
            json.dumps(spec),
            enabled,
            run_at,
            NOW,
            NOW,
            declared_id,
        ),
    )


def _old_rows(tmp_path: Path) -> tuple[sqlite3.Connection, str, str, str]:
    """A pipeline agent with a wake-up and a note, one with a wake-up and no
    note, and a code agent with declared items."""
    conn = _db_before(tmp_path)
    pipeline = old_agent(conn, store.parse_definition(json.dumps(definition())))
    plain = old_agent(
        conn, store.parse_definition(json.dumps(definition(name="Plain")))
    )
    code = old_agent(
        conn,
        store.parse_definition(json.dumps(definition(name="Coder", kind="code"))),
    )
    wake = {"min_interval_seconds": 43200, "note": "Check the heating rules."}
    for agent_id, value in (
        (pipeline.id, wake),
        (plain.id, {"min_interval_seconds": 3600, "note": None}),
        (code.id, {"min_interval_seconds": 7200, "note": None}),
    ):
        conn.execute(
            "UPDATE agent_versions SET definition = json_set(definition,"
            " '$.wake_up', json(?)) WHERE agent_id = ?",
            (json.dumps(value), agent_id),
        )
    conn.execute(
        "UPDATE agents SET builtin_definition = (SELECT definition FROM"
        " agent_versions WHERE agent_id = agents.id) WHERE id = ?",
        (pipeline.id,),
    )
    _item(
        conn,
        "a1",
        pipeline.id,
        "schedule",
        {"type": "timer", "delay_seconds": 600, "review": False, "note": "once"},
        run_at="2026-12-01T00:10:00+00:00",
    )
    _item(
        conn,
        "a2",
        pipeline.id,
        "schedule",
        {"type": "cron", "cron": "0 4 * * *", "review": True, "note": "review"},
    )
    _item(
        conn,
        "a3",
        pipeline.id,
        "subscription",
        {
            "event_type": "state_changed",
            "entity_ids": ["sensor.room_a_temperature"],
            "debounce_seconds": 5.0,
            "include_own_writes": False,
        },
        enabled=0,
    )
    _item(
        conn,
        "a4",
        pipeline.id,
        "subscription",
        {"event_type": "timer_finished"},
    )
    # The declared items of the code agent, as the sync of CODE_TOML stored
    # them before TASK-160.
    _item(
        conn,
        "c1",
        code.id,
        "schedule",
        {
            "type": "interval",
            "every_seconds": 300,
            "review": False,
            "data": {"purpose": "control"},
        },
        declared_id="tick",
    )
    _item(
        conn,
        "c2",
        code.id,
        "subscription",
        {
            "event_type": "state_changed",
            "entity_ids": ["sensor.room_a_temperature"],
            "include_own_writes": False,
        },
        declared_id="tick",
    )
    _item(
        conn,
        "c3",
        code.id,
        "subscription",
        {
            "event_type": "state_changed",
            "entity_ids": ["sensor.room_a_temperature", "sensor.room_b_temperature"],
            "debounce_seconds": 30.0,
            "include_own_writes": False,
        },
        declared_id="rooms",
    )
    conn.execute(
        "INSERT INTO manage_changes (changed_at, actor_agent_id, tool, action,"
        " target_kind, target_id) VALUES (?, ?, 'manage.create_agent_item',"
        " 'create', 'schedule', 'a1')",
        (NOW, code.id),
    )
    conn.commit()
    return conn, pipeline.id, plain.id, code.id


def _rows(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    return {
        r[0]: {
            "agent_id": r[1],
            "kind": r[2],
            "spec": json.loads(r[3]),
            "enabled": r[4],
            "run_at": r[5],
            "declared_id": r[6],
        }
        for r in conn.execute(
            "SELECT id, agent_id, kind, spec, enabled, run_at, declared_id"
            " FROM scheduler_items"
        )
    }


def _apply(conn: sqlite3.Connection) -> None:
    conn.executescript((default_source() / MIGRATION).read_text())


def test_items_become_triggers(tmp_path: Path) -> None:
    conn, pipeline, _, _ = _old_rows(tmp_path)
    _apply(conn)
    rows = _rows(conn)
    assert {r["kind"] for r in rows.values()} == {"trigger"}
    assert rows["a1"]["spec"] == {
        "type": "time",
        "delay_seconds": 600,
        "note": "once",
        "deliver": "code",
    }
    assert rows["a1"]["run_at"] == "2026-12-01T00:10:00+00:00"
    # A review: true schedule keeps code delivery and the review mark, so
    # its invocations still reach the handlers with data.review. It gets no
    # instructions: the fallback gets the effective wake-up note.
    assert rows["a2"]["spec"] == {
        "type": "time",
        "cron": "0 4 * * *",
        "note": "review",
        "deliver": "code",
        "review": True,
    }
    assert rows["a3"]["spec"] == {
        "type": "event",
        "entity_ids": ["sensor.room_a_temperature"],
        "debounce_seconds": 5.0,
        "include_own_writes": False,
        "deliver": "code",
    }
    assert rows["a3"]["enabled"] == 0
    assert rows["a4"]["spec"] == {
        "type": "event",
        "event_type": "timer_finished",
        "deliver": "code",
    }
    # Each migrated spec passes the strict trigger spec models.
    for row in rows.values():
        spec = row["spec"]
        model = TimeTriggerSpec if spec["type"] == "time" else EventTriggerSpec
        model.model_validate(spec)
    assert rows["a1"]["agent_id"] == pipeline


def test_declared_items_match_the_alias_of_agent_toml(tmp_path: Path) -> None:
    """The stored items of a code agent equal the specs that the old-name
    alias of the parser gives, so the first sync after the upgrade changes
    nothing but the new wake trigger."""
    conn, _, _, code = _old_rows(tmp_path)
    _apply(conn)
    rows = {
        r["declared_id"]: r["spec"]
        for r in _rows(conn).values()
        if r["agent_id"] == code
    }
    decl = parse(CODE_TOML)
    assert isinstance(decl, Declarations)
    wanted = {k: v for k, v in decl.triggers.items() if k != "wake"}
    assert rows == wanted
    assert set(rows) == {"tick", "tick_event", "rooms"}
    # The default wake of 24 hours becomes a conversation trigger.
    assert decl.triggers["wake"]["every_seconds"] == 86400
    assert decl.triggers["wake"]["deliver"] == "conversation"


def test_a_taken_event_id_gets_a_free_suffix(tmp_path: Path) -> None:
    """A schedule ``x``, a schedule ``x_event`` and a subscription ``x``:
    the subscription gets ``x_event_2`` in the database and in the alias,
    and the migration does not fail on the unique index."""
    conn = _db_before(tmp_path)
    code = old_agent(
        conn,
        store.parse_definition(json.dumps(definition(name="Clash", kind="code"))),
    )
    _item(
        conn,
        "x1",
        code.id,
        "schedule",
        {"type": "cron", "cron": "0 4 * * *"},
        declared_id="x",
    )
    _item(
        conn,
        "x2",
        code.id,
        "schedule",
        {"type": "cron", "cron": "0 5 * * *"},
        declared_id="x_event",
    )
    _item(
        conn,
        "x3",
        code.id,
        "subscription",
        {"event_type": "door_opened"},
        declared_id="x",
    )
    conn.commit()
    _apply(conn)
    rows = {r["declared_id"]: r["spec"] for r in _rows(conn).values()}
    assert set(rows) == {"x", "x_event", "x_event_2"}
    toml = b"""
[[schedules]]
id = "x"
cron = "0 4 * * *"

[[schedules]]
id = "x_event"
cron = "0 5 * * *"

[[subscriptions]]
id = "x"
kind = "event"
event_type = "door_opened"
"""
    decl = parse(toml)
    assert isinstance(decl, Declarations)
    assert set(decl.triggers) == set(rows)
    assert decl.triggers["x_event_2"]["event_type"] == "door_opened"
    stored = Declarations.from_data(
        "sha",
        {
            "schedules": {
                "x": {"type": "cron", "cron": "0 4 * * *"},
                "x_event": {"type": "cron", "cron": "0 5 * * *"},
            },
            "subscriptions": {"x": {"event_type": "door_opened"}},
        },
    )
    assert set(stored.triggers) == {*rows, "wake"}


def test_wake_up_becomes_a_conversation_trigger(tmp_path: Path) -> None:
    conn, pipeline, plain, code = _old_rows(tmp_path)
    _apply(conn)
    rows = _rows(conn)
    assert rows[f"wakeup-{pipeline}"]["spec"] == {
        "type": "time",
        "every_seconds": 43200,
        "deliver": "conversation",
        "note": "The minimum wake-up of the core (TASK-160).",
        "instructions": "Check the heating rules.",
    }
    # No note: the wake-up note of the settings or the default applies.
    assert "instructions" not in rows[f"wakeup-{plain}"]["spec"]
    assert rows[f"wakeup-{plain}"]["spec"]["every_seconds"] == 3600
    # A code agent never had a wake-up job: it gets no trigger here.
    assert f"wakeup-{code}" not in rows
    # Each definition loses wake_up and still loads.
    count = conn.execute(
        "SELECT COUNT(*) FROM agent_versions WHERE json_type(definition,"
        " '$.wake_up') IS NOT NULL"
    ).fetchone()[0]
    assert count == 0
    builtin = conn.execute(
        "SELECT json_type(builtin_definition, '$.wake_up') FROM agents WHERE id = ?",
        (pipeline,),
    ).fetchone()[0]
    assert builtin is None
    for agent_id in (pipeline, plain, code):
        assert store.find_agent(conn, agent_id) is not None


def test_a_long_note_is_cut_to_the_instructions_limit(tmp_path: Path) -> None:
    """wake_up.note held up to 20,000 characters, trigger instructions hold
    at most MAX_INSTRUCTIONS_CHARS."""
    conn, pipeline, _, _ = _old_rows(tmp_path)
    long = "Check the rules. " * 600
    conn.execute(
        "UPDATE agent_versions SET definition = json_set(definition,"
        " '$.wake_up.note', ?) WHERE agent_id = ?",
        (long, pipeline),
    )
    conn.commit()
    _apply(conn)
    rows = _rows(conn)
    text = rows[f"wakeup-{pipeline}"]["spec"]["instructions"]
    assert text == long[:MAX_INSTRUCTIONS_CHARS]
    TimeTriggerSpec.model_validate(rows[f"wakeup-{pipeline}"]["spec"])
    assert "instructions" not in rows["a2"]["spec"]


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    conn, pipeline, _, _ = _old_rows(tmp_path)
    _apply(conn)
    first = _rows(conn)
    _apply(conn)
    assert _rows(conn) == first
    backup = conn.execute("SELECT COUNT(*) FROM trigger_items_backup").fetchone()[0]
    assert backup == 7
    wake = conn.execute(
        "SELECT wake_up FROM trigger_wake_up_backup WHERE tbl = 'agents'"
    ).fetchone()[0]
    assert json.loads(wake)["min_interval_seconds"] == 43200
    assert pipeline


def test_a_run_again_fixes_the_review_schedule_of_the_earlier_form(
    tmp_path: Path,
) -> None:
    """An earlier form of the migration made a review schedule a
    conversation trigger with the wake-up note as its instructions. A
    further run gives it code delivery and the review mark back."""
    conn, _, _, _ = _old_rows(tmp_path)
    _apply(conn)
    good = _rows(conn)
    conn.execute(
        "UPDATE scheduler_items SET spec = json_set(json_remove(spec, '$.review'),"
        " '$.deliver', 'conversation', '$.instructions', 'Check the heating"
        " rules.') WHERE id = 'a2'"
    )
    conn.commit()
    _apply(conn)
    assert _rows(conn) == good


def test_manage_changes_take_the_trigger_kind(tmp_path: Path) -> None:
    conn, _, _, code = _old_rows(tmp_path)
    _apply(conn)
    old = conn.execute("SELECT target_kind FROM manage_changes").fetchall()
    assert [tuple(r) for r in old] == [("schedule",)]
    conn.execute(
        "INSERT INTO manage_changes (changed_at, actor_agent_id, tool, action,"
        " target_kind) VALUES (?, ?, 'manage.create_agent_item', 'create',"
        " 'trigger')",
        (NOW, code),
    )


def test_revert_puts_the_old_rows_back(tmp_path: Path) -> None:
    conn, pipeline, plain, _ = _old_rows(tmp_path)
    before = _rows(conn)
    _apply(conn)
    # A trigger that the new release made.
    _item(
        conn,
        "n1",
        plain,
        "trigger",
        {
            "type": "time",
            "cron": "0 6 * * *",
            "deliver": "conversation",
            "instructions": "Look at the rooms.",
        },
    )
    # A code trigger with the review mark.
    _item(
        conn,
        "n2",
        plain,
        "trigger",
        {"type": "time", "cron": "0 7 * * *", "deliver": "code", "review": True},
    )
    conn.commit()
    conn.executescript(REVERT.read_text())
    after = _rows(conn)
    assert after.pop("n1")["spec"] == {
        "type": "cron",
        "cron": "0 6 * * *",
        "review": True,
    }
    assert after.pop("n2")["spec"] == {
        "type": "cron",
        "cron": "0 7 * * *",
        "review": True,
    }
    assert after == before
    wake = conn.execute(
        "SELECT json_extract(definition, '$.wake_up.min_interval_seconds')"
        " FROM agent_versions WHERE agent_id = ?",
        (pipeline,),
    ).fetchone()[0]
    assert wake == 43200
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM schema_migrations WHERE version = ?", (VERSION,)
        ).fetchone()[0]
        == 0
    )
