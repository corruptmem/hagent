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
    # The lifted definitions are valid (TASK-82.1 drops the worker limits
    # on load).
    assert store.get_agent(conn, old.id) is not None


REVERT = (
    Path(__file__).resolve().parents[1]
    / "src/hagent_app/storage/revert/20261202074107_raise_runaway_limits.sql"
)


def test_the_revert_file_restores_the_old_json(tmp_path: Path) -> None:
    """Review S6: the migration copies each row that it changes, and the
    revert file puts the old JSON back byte for byte. A row that changed
    after the migration keeps that change, and gets the old limit back."""
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, default_source())
    conn.execute("DELETE FROM schema_migrations WHERE version = 20261202074107")
    conn.execute("DROP TABLE runaway_limits_backup")
    same = store.create_agent(
        conn, store.parse_definition(json.dumps(definition(kind="code")))
    )
    edited = store.create_agent(
        conn,
        store.parse_definition(json.dumps(definition(kind="code", name="Other"))),
    )
    for path, (value, _new) in OLD.items():
        conn.execute(
            "UPDATE agent_versions SET definition = json_set(definition, ?, ?)",
            (path, value),
        )
    # Text with spaces: json_set would write it in another form.
    conn.execute(
        "UPDATE agent_versions SET definition = json_set(definition, '$.x', 1) "
        "WHERE agent_id = ?",
        (same.id,),
    )
    conn.execute(
        "UPDATE agent_versions SET definition = replace(definition, ',', ', ') "
        "WHERE agent_id = ?",
        (same.id,),
    )
    settings = json.dumps({"runs_per_turn": 10, "cpu_seconds": 30}, indent=1)
    conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES "
        "('sandbox_limits', ?, 't')",
        (settings,),
    )

    def rows() -> dict[str, str]:
        found = conn.execute(
            "SELECT agent_id, definition FROM agent_versions"
        ).fetchall()
        return {r[0]: r[1] for r in found}

    before = rows()
    migrate(conn, default_source())
    assert rows() != before
    # A change after the migration: a new field in the edited agent.
    conn.execute(
        "UPDATE agent_versions SET definition = json_set(definition, '$.y', 2) "
        "WHERE agent_id = ?",
        (edited.id,),
    )
    conn.executescript(REVERT.read_text())
    after = rows()
    assert after[same.id] == before[same.id]
    for path, (value, _new) in OLD.items():
        got = conn.execute(
            "SELECT json_extract(definition, ?), json_extract(definition, '$.y') "
            "FROM agent_versions WHERE agent_id = ?",
            (path, edited.id),
        ).fetchone()
        assert tuple(got) == (value, 2), path
    value = conn.execute(
        "SELECT value FROM app_settings WHERE key = 'sandbox_limits'"
    ).fetchone()[0]
    assert value == settings
    assert 20261202074107 not in {
        r[0] for r in conn.execute("SELECT version FROM schema_migrations")
    }
    # A later upgrade runs the migration again.
    assert 20261202074107 in migrate(conn, default_source())


# The bounds of the release before the migration (0.5.24).
OLD_BOUNDS = {
    "$.worker.tool_calls": (10_000, 500),
    "$.worker.model_calls": (200, 10),
    "$.budget.max_tool_calls": (500, 20),
    "$.turns.fix_attempts": (20, 3),
}


def test_the_revert_lowers_a_row_written_after_the_upgrade(tmp_path: Path) -> None:
    """Re-review F1: a definition version written after the upgrade holds
    the new defaults and is not in the backup. The revert lowers each value
    above the old bound, so the older release can parse each row."""
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, default_source())
    # A new agent after the upgrade: to_json writes the new defaults.
    agent = store.create_agent(
        conn, store.parse_definition(json.dumps(definition(kind="code")))
    )
    conn.execute(
        "UPDATE agent_versions SET definition = "
        "json_set(definition, '$.sandbox.runs_per_turn', 500) WHERE agent_id = ?",
        (agent.id,),
    )
    # A row written after the upgrade and before TASK-82.1 also holds the
    # new worker limits and the turn limit of the budget. A row of a later
    # release holds none of them (the definition drops them).
    conn.execute(
        "UPDATE agent_versions SET definition = json_set(definition, "
        "'$.worker', json(?), '$.budget.max_tool_calls', 10000) WHERE agent_id = ?",
        (json.dumps({"tool_calls": 100_000, "model_calls": 1000}), agent.id),
    )
    conn.execute(
        "UPDATE agents SET builtin_definition = (SELECT definition FROM "
        "agent_versions WHERE agent_id = ?) WHERE id = ?",
        (agent.id, agent.id),
    )
    conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES "
        "('sandbox_limits', ?, 't')",
        (json.dumps({"runs_per_turn": 1000}),),
    )
    for column, table in (
        ("definition", "agent_versions"),
        ("builtin_definition", "agents"),
    ):
        row = conn.execute(f"SELECT {column} FROM {table}").fetchone()[0]  # noqa: S608
        assert (
            json.loads(row)["worker"]["tool_calls"]
            > OLD_BOUNDS["$.worker.tool_calls"][0]
        )
    conn.executescript(REVERT.read_text())
    for column, table in (
        ("definition", "agent_versions"),
        ("builtin_definition", "agents"),
    ):
        data = json.loads(
            conn.execute(f"SELECT {column} FROM {table}").fetchone()[0]  # noqa: S608
        )
        for path, (bound, default) in OLD_BOUNDS.items():
            section, key = path[2:].split(".")
            if path == "$.turns.fix_attempts":
                # TASK-82.4 removed the field: a new row has none.
                assert key not in data[section]
                continue
            assert data[section][key] == default, (table, path)
            assert data[section][key] <= bound
        assert data["sandbox"]["runs_per_turn"] is None
    value = conn.execute(
        "SELECT value FROM app_settings WHERE key = 'sandbox_limits'"
    ).fetchone()[0]
    assert json.loads(value)["runs_per_turn"] == 10
