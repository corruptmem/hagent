"""The migration that drops the tables of the pipeline harness (TASK-255.3),
and its revert file.

The test builds a database at the version before the migration, with a
pipeline setting, a setting of another harness and a rule row. It checks:

- the pipeline tables are gone, and ``pipeline_prune`` stays;
- the pipeline settings move to ``pipeline_settings_backup``, and the other
  settings stay;
- the revert file builds the same schema again and gives the settings
  back, and the migration runs again after it.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.migrations import DROP_CODE_HARNESS, DROP_PIPELINE, before

REVERT = (
    Path(__file__).resolve().parents[1]
    / "src/hagent_app/storage/revert/20261218224337_drop_pipeline.sql"
)
DROPPED = {
    "manage_changes",
    "pipeline_rollbacks",
    "pipeline_versions",
    "history_entries",
    "history_epochs",
    "turn_compactions",
    "turn_tool_calls",
    "turns",
    "rule_shadow_runs",
    "rule_trials",
    "rule_backtest_cases",
    "rule_backtests",
    "rule_stats",
    "rule_versions",
    "rules",
}


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {str(row[0]) for row in rows}


def _schema(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
    ).fetchall()
    return {(str(row[0]), str(row[1])) for row in rows}


def _settings(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    return {str(row[0]): str(row[1]) for row in rows}


def _old(tmp_path: Path) -> sqlite3.Connection:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, DROP_PIPELINE))
    conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES "
        "('pipeline.review_prompt', '\"Review.\"', 't'), "
        "('code.daily_budget_usd', '2.5', 't')"
    )
    conn.execute(
        "INSERT INTO agents (id, name, current_version, created_at, updated_at,"
        " kind) VALUES ('a', 'A', 1, 't', 't', 'pipeline')"
    )
    conn.execute(
        "INSERT INTO rules (id, agent_id, position, state, current_version,"
        " latest_version, created_at, updated_at) VALUES ('r', 'a', 0, 'active',"
        " 1, 1, 't', 't')"
    )
    return conn


def test_the_migration_drops_the_pipeline_tables(tmp_path: Path) -> None:
    conn = _old(tmp_path)
    assert _tables(conn) >= DROPPED
    # The next drop (TASK-255.4) takes the settings of the code harness.
    assert migrate(conn, before(tmp_path, DROP_CODE_HARNESS)) == [DROP_PIPELINE]
    tables = _tables(conn)
    assert tables & DROPPED == set()
    assert "pipeline_prune" in tables
    assert _settings(conn) == {"code.daily_budget_usd": "2.5"}
    backup = conn.execute("SELECT key, value FROM pipeline_settings_backup")
    assert [tuple(row) for row in backup] == [("pipeline.review_prompt", '"Review."')]
    # The agent of the removed kind stays: the agents list reports it.
    assert conn.execute("SELECT kind FROM agents").fetchone()[0] == "pipeline"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_the_revert_gives_the_old_schema_back(tmp_path: Path) -> None:
    conn = _old(tmp_path)
    old_schema = _schema(conn)
    old_settings = _settings(conn)
    source = before(tmp_path, DROP_CODE_HARNESS)
    migrate(conn, source)
    conn.executescript(REVERT.read_text())
    assert _schema(conn) == old_schema
    assert _settings(conn) == old_settings
    assert "pipeline_settings_backup" not in _tables(conn)
    # The rows of the dropped tables do not come back.
    assert conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0] == 0
    # The migration runs again after the revert.
    assert migrate(conn, source) == [DROP_PIPELINE]


def test_a_new_database_has_no_pipeline_table(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    applied = migrate(conn, default_source())
    assert applied[-1] >= DROP_PIPELINE
    assert _tables(conn) & DROPPED == set()
    assert _settings(conn) == {}
