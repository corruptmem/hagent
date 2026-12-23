"""The migration that drops the tables of the code harness (TASK-255.4), and
its revert file.

The test builds a database at the version before the migration, with the
rows of a code agent and of a machine agent. It checks:

- the tables of the code harness are gone, and the tables that machine agents
  use keep their rows and still take new rows;
- the settings of the code harness move to ``code_settings_backup``, and the
  retention values move to ``machine.record_retention``;
- the old permitted reads get the flag ``code_read``;
- the revert file builds the same schema again and gives the settings back,
  and the migration runs again after it.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hagent_app.settings.model import RecordRetention
from hagent_app.storage import connect, migrate
from helpers.migrations import DROP_CODE_HARNESS, before

REVERT = (
    Path(__file__).resolve().parents[1]
    / "src/hagent_app/storage/revert"
    / f"{DROP_CODE_HARNESS}_drop_code_harness.sql"
)
DROPPED = {
    "code_declarations",
    "code_envs",
    "code_fingerprints",
    "code_goal_outcomes",
    "code_guarded_changes",
    "code_input_values",
    "code_invocations",
    "code_repo_events",
    "code_retention",
    "code_retention_legacy",
    "code_shadow_writes",
    "code_stale_outputs",
    "code_turn_chats",
    "code_turn_tool_calls",
    "code_turns",
    "code_wakes",
    "sandbox_uids",
}
KEPT = {"code_chat_posts", "code_pins", "code_pin_replies", "invocation_records"}
CODE = "c" * 32
BOX = "b" * 32
T = "2026-12-01T00:00:00+00:00"
SETTINGS = {
    "code.daily_budget_usd": 2.5,
    "code.code_retention": {"turn_days": 30, "trace_days": 5, "audit_read_days": 9},
    "sandbox_memory_guard": {"reserve_mb": 100},
    "machine.daily_budget_usd": 7.0,
    "pin_notify": "notify.phone",
}


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {str(row[0]) for row in rows}


def _schema(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
    ).fetchall()
    return {(str(row[0]), str(row[1])) for row in rows}


def _settings(conn: sqlite3.Connection) -> dict[str, object]:
    rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    return {str(row[0]): json.loads(row[1]) for row in rows}


def _audit(conn: sqlite3.Connection, agent_id: str, tool: str, origin: str) -> int:
    cur = conn.execute(
        "INSERT INTO tool_audit (created_at, agent_id, agent_version, tool, level,"
        " request, decision, status, origin)"
        " VALUES (?, ?, 1, ?, 'read', '{}', 'allowed', 'ok', ?)",
        (T, agent_id, tool, origin),
    )
    return int(cur.lastrowid or 0)


def _post_and_pin(conn: sqlite3.Connection, key: str, agent_id: str) -> None:
    conn.execute(
        "INSERT INTO code_chat_posts (id, agent_id, origin, text, created_at)"
        " VALUES (?, ?, 'code', 'hello', ?)",
        (key, agent_id, T),
    )
    conn.execute(
        "INSERT INTO code_pins (id, agent_id, message_id, title, pinned_at)"
        " VALUES (?, ?, ?, 'Pin', ?)",
        (key, agent_id, f"post-{key}", T),
    )


def _old(tmp_path: Path) -> sqlite3.Connection:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, DROP_CODE_HARNESS))
    for name, value in SETTINGS.items():
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, 't')",
            (name, json.dumps(value)),
        )
    for agent_id, kind in ((CODE, "code"), (BOX, "machine")):
        conn.execute(
            "INSERT INTO agents (id, name, current_version, created_at, updated_at,"
            " kind) VALUES (?, ?, 1, 't', 't', ?)",
            (agent_id, kind, kind),
        )
        conn.execute(
            "INSERT INTO agent_versions (agent_id, version, definition, change,"
            " created_at) VALUES (?, 1, ?, 'create', 't')",
            (agent_id, json.dumps({"name": kind, "kind": kind})),
        )
    conn.execute(
        "INSERT INTO code_turns (id, agent_id, started_at, reasons, wake, status,"
        " number) VALUES (1, ?, 't', '[]', '{}', 'ok', 1)",
        (CODE,),
    )
    conn.execute("INSERT INTO code_turn_chats VALUES ('chat', 1)")
    conn.execute("INSERT INTO code_declarations VALUES (?, 'sha', '{}', 't')", (CODE,))
    _post_and_pin(conn, "p1", BOX)
    return conn


def test_the_migration_drops_the_tables_of_the_code_harness(tmp_path: Path) -> None:
    conn = _old(tmp_path)
    assert _tables(conn) >= DROPPED | KEPT
    assert migrate(conn)[0] == DROP_CODE_HARNESS
    tables = _tables(conn)
    assert tables & DROPPED == set()
    assert tables >= KEPT
    # No view, trigger or index that stays names a dropped table.
    for name, sql in _schema(conn):
        assert not [t for t in DROPPED if t in sql.split()], name
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    # The stored agent of the removed kind stays, and the rows of the machine
    # agent stay and take new ones.
    kinds = {r[0] for r in conn.execute("SELECT kind FROM agents")}
    assert kinds == {"code", "machine"}
    _post_and_pin(conn, "p2", BOX)
    pins = {r[0] for r in conn.execute("SELECT id FROM code_pins")}
    assert pins == {"p1", "p2"}
    assert _audit(conn, BOX, "ha.call_service", "code") > 0


def test_the_settings_move(tmp_path: Path) -> None:
    conn = _old(tmp_path)
    migrate(conn)
    retention = {"audit_read_days": 9, "chat_days": 30}
    assert _settings(conn) == {
        "machine.daily_budget_usd": 7.0,
        "pin_notify": "notify.phone",
        "machine.record_retention": retention,
    }
    assert RecordRetention.model_validate(retention).chat_days == 30
    rows = conn.execute("SELECT key, value FROM code_settings_backup")
    assert {r[0]: json.loads(r[1]) for r in rows} == {
        k: v for k, v in SETTINGS.items() if k.startswith(("code.", "sandbox_"))
    }


def test_the_old_permitted_reads_get_the_flag(tmp_path: Path) -> None:
    conn = _old(tmp_path)
    ids = {
        "pruned": _audit(conn, CODE, "ha.get_state", "code"),
        "read": _audit(conn, CODE, "ha.get_state", "code"),
        "write": _audit(conn, CODE, "ha.call_service", "code"),
        "after": _audit(conn, CODE, "ha.get_state", "code"),
    }
    conn.execute(
        "INSERT OR REPLACE INTO code_retention_legacy (id, through, next_id)"
        " VALUES (1, ?, ?)",
        (ids["write"], ids["read"]),
    )
    migrate(conn)
    flagged = {r[0] for r in conn.execute("SELECT id FROM tool_audit WHERE code_read")}
    assert flagged == {ids["read"]}


def test_the_revert_gives_the_old_schema_back(tmp_path: Path) -> None:
    conn = _old(tmp_path)
    old_schema = _schema(conn)
    # The next migrations have their own revert files and tests.
    only = before(tmp_path / "only", DROP_CODE_HARNESS + 1)
    assert migrate(conn, only) == [DROP_CODE_HARNESS]
    conn.executescript(REVERT.read_text())
    assert _schema(conn) == old_schema
    assert _settings(conn) == SETTINGS
    # The rows of the dropped tables do not come back.
    assert conn.execute("SELECT COUNT(*) FROM code_turns").fetchone()[0] == 0
    assert migrate(conn, only) == [DROP_CODE_HARNESS]


def test_a_new_database_has_no_table_of_the_code_harness(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    assert migrate(conn)[-1] >= DROP_CODE_HARNESS
    assert _tables(conn) & DROPPED == set()
    assert _settings(conn) == {}
