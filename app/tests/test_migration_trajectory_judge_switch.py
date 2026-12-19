"""The migration that maps the old flag ``capabilities.trajectory_judge`` of
release 0.6.0 to the switch ``trajectory_judge.enabled`` (TASK-242)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from hagent_app.agents import store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import definition
from helpers.migrations import before

MIGRATION = "20261212045621_trajectory_judge_switch.sql"
REVERT = (
    Path(__file__).resolve().parents[1] / "src/hagent_app/storage/revert" / MIGRATION
)

# The capability flags of a code definition of release 0.6.0. The live
# Heating Agent had trajectory_judge false from definition version 18.
OLD_FLAGS: dict[str, bool] = {
    "thinking": True,
    "announce_working_directory": True,
    "report_stale_files": True,
    "current_time": True,
    "goal": True,
    "report_tool_errors": True,
    "handle_deferred_tool_calls": True,
    "planning": True,
    "smart_search": True,
    "tool_search": True,
    "use_thread_executor": True,
    "native_compaction": True,
    "cache_expiry_compaction": True,
    "cold_cache_reset": True,
    "memory": True,
    "advisor": True,
    "background_tools": True,
    "file_understanding": True,
    "web_search": True,
    "web_fetch": True,
    "sub_agents": True,
    "dynamic_workflow": True,
    "code_mode": True,
    "trajectory_judge": True,
    "refine_output": False,
}


def _create(conn: sqlite3.Connection, **changes: Any) -> str:
    agent = store.create_agent(
        conn, store.parse_definition(json.dumps(definition(**changes)))
    )
    return agent.id


def _set_flags(conn: sqlite3.Connection, agent_id: str, judge: bool) -> None:
    """Write the old capability flags into the current version, as release
    0.6.0 stored them, with no switch."""
    flags = {**OLD_FLAGS, "trajectory_judge": judge}
    conn.execute(
        "UPDATE agent_versions SET definition = json_set("
        "json_remove(definition, '$.trajectory_judge'), '$.capabilities', json(?))"
        " WHERE agent_id = ?",
        (json.dumps(flags), agent_id),
    )


def _old_rows(tmp_path: Path) -> tuple[sqlite3.Connection, dict[str, str]]:
    """A database as release 0.6.0 stored it: a code agent with the judge
    off (shaped like the live Heating Agent at version 18, with earlier
    versions that had the judge on), a code agent with the judge on, and a
    machine agent with the old flag false (a pipeline agent before
    TASK-255.3)."""
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, default_source())
    ids = {
        "off": _create(
            conn,
            name="Heating",
            kind="code",
            operator_instructions="Keep the rooms warm.",
        ),
        "on": _create(conn, name="Lights", kind="code"),
        "machine": _create(conn, name="Machine", kind="machine"),
    }
    off = ids["off"]
    conn.execute(
        "INSERT INTO agent_versions (agent_id, version, definition, change,"
        " created_at) SELECT agent_id, version + 1, definition, 'edit',"
        " created_at FROM agent_versions WHERE agent_id = ?",
        (off,),
    )
    conn.execute("UPDATE agents SET current_version = 2 WHERE id = ?", (off,))
    _set_flags(conn, ids["on"], judge=True)
    _set_flags(conn, ids["machine"], judge=False)
    for version, judge in ((1, True), (2, False)):
        flags = {**OLD_FLAGS, "trajectory_judge": judge}
        conn.execute(
            "UPDATE agent_versions SET definition = json_set("
            "json_remove(definition, '$.trajectory_judge'), '$.capabilities',"
            " json(?)) WHERE agent_id = ? AND version = ?",
            (json.dumps(flags), off, version),
        )
    conn.commit()
    return conn, ids


def _switch(conn: sqlite3.Connection, agent_id: str, version: int) -> object:
    row = conn.execute(
        "SELECT json_extract(definition, '$.trajectory_judge') FROM agent_versions"
        " WHERE agent_id = ? AND version = ?",
        (agent_id, version),
    ).fetchone()
    return None if row[0] is None else json.loads(row[0])


def test_the_old_flag_false_keeps_the_judge_off_after_the_upgrade(
    tmp_path: Path,
) -> None:
    """TASK-242 AC3: the version with the old flag false loads with the
    switch off. The earlier version and the other agents keep the judge on.
    A second run changes nothing."""
    conn, ids = _old_rows(tmp_path)
    off = ids["off"]
    assert _switch(conn, off, 2) is None
    # With no migration, the model drops the old flag: the judge is on.
    assert store.get_agent(conn, off).definition.trajectory_judge.enabled
    conn.executescript((default_source() / MIGRATION).read_text())
    assert _switch(conn, off, 2) == {"enabled": False}
    assert _switch(conn, off, 1) is None
    agent = store.get_agent(conn, off)
    assert agent is not None
    assert agent.version == 2
    assert not agent.definition.trajectory_judge.enabled
    assert agent.definition.operator_instructions == "Keep the rooms warm."
    assert agent.definition.capabilities is None
    assert "capabilities" not in agent.definition.to_data()
    assert agent.definition.to_data()["trajectory_judge"] == {"enabled": False}
    for other in ("on", "machine"):
        loaded = store.get_agent(conn, ids[other])
        assert loaded is not None
        assert loaded.definition.trajectory_judge.enabled
        assert _switch(conn, ids[other], 1) is None
    before = conn.execute("SELECT definition FROM agent_versions").fetchall()
    conn.executescript((default_source() / MIGRATION).read_text())
    assert conn.execute("SELECT definition FROM agent_versions").fetchall() == before


def test_a_restore_of_the_old_version_keeps_the_judge_off(tmp_path: Path) -> None:
    """A restore of version 1 after the upgrade turns the judge on again (the
    operator had it on then), and a restore of version 2 turns it off. Each
    new version holds the switch, not the old flag."""
    conn, ids = _old_rows(tmp_path)
    conn.executescript((default_source() / MIGRATION).read_text())
    agent, _ = store.restore_version(conn, ids["off"], 1)
    assert agent.version == 3
    assert agent.definition.trajectory_judge.enabled
    agent, _ = store.restore_version(conn, ids["off"], 2)
    assert agent.version == 4
    assert not agent.definition.trajectory_judge.enabled
    assert _switch(conn, ids["off"], 3) == {"enabled": True}
    assert _switch(conn, ids["off"], 4) == {"enabled": False}
    row = conn.execute(
        "SELECT json_type(definition, '$.capabilities') FROM agent_versions"
        " WHERE agent_id = ? AND version = 4",
        (ids["off"],),
    ).fetchone()
    assert row[0] is None


def test_the_revert_puts_the_old_flag_back(tmp_path: Path) -> None:
    """The revert file removes the switch and sets the old flag where the
    switch is off, so release 0.6.0 keeps the judge off."""
    conn, ids = _old_rows(tmp_path)
    conn.executescript((default_source() / MIGRATION).read_text())
    # Versions that this release wrote hold the switch and no old flag.
    store.restore_version(conn, ids["off"], 1)
    store.restore_version(conn, ids["off"], 2)
    conn.executescript(REVERT.read_text())
    rows = conn.execute(
        "SELECT agent_id, version, json_extract(definition,"
        " '$.capabilities.trajectory_judge'), json_type(definition,"
        " '$.trajectory_judge') FROM agent_versions"
    ).fetchall()
    found = {(r[0], r[1]): (r[2], r[3]) for r in rows}
    assert found[(ids["off"], 1)] == (1, None)
    assert found[(ids["off"], 2)] == (0, None)
    assert found[(ids["off"], 3)] == (None, None)
    assert found[(ids["off"], 4)] == (0, None)
    assert found[(ids["on"], 1)] == (1, None)
    assert not conn.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 20261212045621"
    ).fetchone()


# The newest migration of release 0.6.0 (commit 0e5e3540). Each later file
# has a higher version, and no file of 0.6.0 changed after it.
LAST_OF_0_6_0 = 20261209091407


def _old_definition(judge: bool, **changes: Any) -> dict[str, Any]:
    """A code definition as release 0.6.0 stored it: the full capability
    flags and no switch."""
    data = definition(kind="code", **changes)
    data["capabilities"] = {**OLD_FLAGS, "trajectory_judge": judge}
    data.pop("trajectory_judge", None)
    return data


def test_the_chain_from_the_0_6_0_schema_keeps_the_judge_off(
    tmp_path: Path,
) -> None:
    """TASK-242 review m6: a database at the schema of release 0.6.0, with
    rows shaped like the live Heating Agent (version 1 with the judge on,
    version 2 with it off) and a built-in copy, migrates to this release.
    The agent loads with the judge off; version 1 keeps it on."""
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, LAST_OF_0_6_0 + 1))
    applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
    assert max(applied) == LAST_OF_0_6_0
    at = "2026-12-12T04:00:00+00:00"
    agent_id = "a" * 32
    versions = {
        1: _old_definition(True, name="Heating", operator_instructions="Warm."),
        2: _old_definition(False, name="Heating", operator_instructions="Warm."),
    }
    conn.execute(
        "INSERT INTO agents (id, name, current_version, created_at, updated_at,"
        " builtin_definition, kind) VALUES (?, 'Heating', 2, ?, ?, ?, 'code')",
        (agent_id, at, at, json.dumps(versions[2])),
    )
    for version, data in versions.items():
        conn.execute(
            "INSERT INTO agent_versions (agent_id, version, definition, change,"
            " created_at) VALUES (?, ?, ?, ?, ?)",
            (agent_id, version, json.dumps(data), "edit", at),
        )
    conn.commit()
    migrate(conn, default_source())
    assert int(MIGRATION.split("_", maxsplit=1)[0]) in {
        r[0] for r in conn.execute("SELECT version FROM schema_migrations")
    }
    agent = store.get_agent(conn, agent_id)
    assert agent.version == 2
    assert not agent.definition.trajectory_judge.enabled
    assert agent.definition.operator_instructions == "Warm."
    assert _switch(conn, agent_id, 1) is None
    assert _switch(conn, agent_id, 2) == {"enabled": False}
    builtin = conn.execute(
        "SELECT json_extract(builtin_definition, '$.trajectory_judge')"
        " FROM agents WHERE id = ?",
        (agent_id,),
    ).fetchone()[0]
    assert json.loads(builtin) == {"enabled": False}


def test_the_migration_maps_a_builtin_copy(tmp_path: Path) -> None:
    """Review m4 (M15): the built-in copy of a definition gets the switch
    the same way as its versions."""
    conn, ids = _old_rows(tmp_path)
    for key, judge in (("off", False), ("on", True)):
        conn.execute(
            "UPDATE agents SET builtin_definition = ? WHERE id = ?",
            (json.dumps(_old_definition(judge)), ids[key]),
        )
    conn.executescript((default_source() / MIGRATION).read_text())
    rows = dict(
        conn.execute(
            "SELECT id, json_extract(builtin_definition, '$.trajectory_judge')"
            " FROM agents WHERE builtin_definition IS NOT NULL"
        ).fetchall()
    )
    assert json.loads(rows[ids["off"]]) == {"enabled": False}
    assert rows[ids["on"]] is None


def test_the_revert_sets_the_old_flag_under_a_null_capabilities(
    tmp_path: Path,
) -> None:
    """Review m4 (M17): a version with ``capabilities: null`` and the
    switch off gets the old flag false after the revert. Release 0.6.0 then
    keeps the judge off."""
    conn, ids = _old_rows(tmp_path)
    conn.executescript((default_source() / MIGRATION).read_text())
    conn.execute(
        "UPDATE agent_versions SET definition = json_set(definition,"
        " '$.capabilities', json('null')) WHERE agent_id = ? AND version = 2",
        (ids["off"],),
    )
    conn.executescript(REVERT.read_text())
    row = conn.execute(
        "SELECT json_extract(definition, '$.capabilities.trajectory_judge'),"
        " json_type(definition, '$.trajectory_judge') FROM agent_versions"
        " WHERE agent_id = ? AND version = 2",
        (ids["off"],),
    ).fetchone()
    assert tuple(row) == (0, None)
