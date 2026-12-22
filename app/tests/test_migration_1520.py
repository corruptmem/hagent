"""Migration 1520: the provider request ID columns (TASK-91).

The test builds a database at migration 1500 with a provider call. Then it
applies migration 1520 and checks that the row stays with no request ID,
and that the new columns take a value.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.migrations import DROP_CODE_HARNESS, before

NOW = "2026-12-01T00:00:00+00:00"


def _db_at(tmp_path: Path, last: int) -> sqlite3.Connection:
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) <= last:
            (early / item.name).write_text(item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def test_the_request_id_columns_are_added(tmp_path: Path) -> None:
    conn = _db_at(tmp_path, 1500)
    conn.execute(
        "INSERT INTO provider_calls (started_at, finished_at, budget_day,"
        " provider, call_type, model, status, error, input_tokens,"
        " output_tokens, cost_pusd, cost_source) VALUES"
        " (?, ?, '2026-12-01', 'openai', 'chat', 'm', 'error', 'x', 0, 0, 0,"
        " 'none')",
        (NOW, NOW),
    )
    for table in ("provider_calls", "code_turns", "invocations"):
        assert "request_id" not in _columns(conn, table)
    migrate(conn, before(tmp_path, DROP_CODE_HARNESS))
    for table in ("provider_calls", "code_turns", "invocations"):
        assert "request_id" in _columns(conn, table)
    [row] = conn.execute("SELECT error, request_id FROM provider_calls").fetchall()
    assert tuple(row) == ("x", None)
    conn.execute("UPDATE provider_calls SET request_id = 'req_1'")
    [(stored,)] = conn.execute("SELECT request_id FROM provider_calls").fetchall()
    assert stored == "req_1"
