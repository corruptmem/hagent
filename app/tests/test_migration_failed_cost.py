"""Migration of the cost sources of failed provider calls (TASK-169).

The test builds a database with the migrations before the new one and a
provider call with the cost source ``reserved``. Then it applies the new
migration. The row stays as it is, and the new cost sources ``refused``
and ``estimated`` are allowed.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source

NOW = "2026-12-01T00:00:00+00:00"
VERSION = 20261206025138


def _db_before(tmp_path: Path) -> sqlite3.Connection:
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name.split("_")[0]) < VERSION:
            (early / item.name).write_text(item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    return conn


def _insert(conn: sqlite3.Connection, source: str, cost: int) -> None:
    conn.execute(
        "INSERT INTO provider_calls (started_at, finished_at, budget_day,"
        " agent_id, provider, call_type, model, status, error, cost_pusd,"
        " cost_source, reserved_pusd, stream_stats) VALUES"
        " (?, ?, '2026-12-01', 'a1', 'openai', 'chat', 'm', 'error', 'x', ?,"
        " ?, ?, '{\"streamed\": true}')",
        (NOW, NOW, cost, source, cost),
    )


def test_old_rows_stay_and_new_sources_are_allowed(tmp_path: Path) -> None:
    conn = _db_before(tmp_path)
    _insert(conn, "reserved", 700)
    with pytest.raises(sqlite3.IntegrityError):
        _insert(conn, "estimated", 1)
    cursor = conn.execute("SELECT * FROM provider_calls")
    before = [tuple(r) for r in cursor]
    # Later migrations can add columns (TASK-198): compare the old ones.
    columns = ", ".join(d[0] for d in cursor.description)
    migrate(conn, default_source())
    select = f"SELECT {columns} FROM provider_calls"  # noqa: S608 - known names
    after = [tuple(r) for r in conn.execute(select)]
    assert after == before
    _insert(conn, "estimated", 10)
    _insert(conn, "refused", 0)
    with pytest.raises(sqlite3.IntegrityError):
        _insert(conn, "guessed", 1)
    indexes = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
            " AND tbl_name = 'provider_calls'"
        )
    }
    assert {"provider_calls_day", "provider_calls_invocation"} <= indexes
