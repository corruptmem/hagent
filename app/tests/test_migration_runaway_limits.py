"""The migration that lifts the old runaway limits (TASK-109).

The test makes a database with each migration, puts the old defaults into
the stored definitions and settings, and runs the migration file again.
Each value that is exactly the old default gets the new default. Another
value stays.
"""

from __future__ import annotations

import json
from pathlib import Path

from hagent_app.agents import store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import definition

MIGRATION = "20261202074107_raise_runaway_limits.sql"
OLD = {
    "$.worker.model_calls": (10, 1000),
    "$.worker.tool_calls": (500, 100_000),
    "$.budget.max_tool_calls": (20, 10_000),
    "$.turns.fix_attempts": (3, 50),
}


def test_old_defaults_are_lifted_and_other_values_stay(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, default_source())
    old = store.create_agent(
        conn, store.parse_definition(json.dumps(definition(kind="code")))
    )
    kept = store.create_agent(
        conn,
        store.parse_definition(json.dumps(definition(kind="code", name="Other"))),
    )
    for path, (value, _new) in OLD.items():
        conn.execute(
            "UPDATE agent_versions SET definition = json_set(definition, ?, ?) "
            "WHERE agent_id = ?",
            (path, value, old.id),
        )
        conn.execute(
            "UPDATE agent_versions SET definition = json_set(definition, ?, ?) "
            "WHERE agent_id = ?",
            (path, value + 1, kept.id),
        )
    conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES "
        "('sandbox_limits', ?, 't')",
        (json.dumps({"runs_per_turn": 10, "cpu_seconds": 30}),),
    )
    conn.executescript((default_source() / MIGRATION).read_text())
    for path, (value, new) in OLD.items():
        got = conn.execute(
            "SELECT json_extract(definition, ?) FROM agent_versions WHERE agent_id = ?",
            (path, old.id),
        ).fetchone()[0]
        assert got == new, path
        got = conn.execute(
            "SELECT json_extract(definition, ?) FROM agent_versions WHERE agent_id = ?",
            (path, kept.id),
        ).fetchone()[0]
        assert got == value + 1, path
    limits = json.loads(
        conn.execute(
            "SELECT value FROM app_settings WHERE key = 'sandbox_limits'"
        ).fetchone()[0]
    )
    assert limits == {"runs_per_turn": 1000, "cpu_seconds": 30}
    # The lifted definitions are valid.
    assert store.get_agent(conn, old.id).definition.worker.model_calls == 1000
