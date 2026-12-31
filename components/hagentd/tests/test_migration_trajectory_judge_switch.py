"""The migration that maps the old flag ``capabilities.trajectory_judge`` of
release 0.6.0 to the switch ``trajectory_judge.enabled`` (TASK-242)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import definition
from helpers.migrations import before

MIGRATION = "20261212045621_trajectory_judge_switch.sql"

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


def _switch(conn: sqlite3.Connection, agent_id: str, version: int) -> object:
    row = conn.execute(
        "SELECT json_extract(definition, '$.trajectory_judge') FROM agent_versions"
        " WHERE agent_id = ? AND version = ?",
        (agent_id, version),
    ).fetchone()
    return None if row[0] is None else json.loads(row[0])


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
    The current version has the judge off; version 1 keeps it on."""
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
    assert _switch(conn, agent_id, 1) is None
    assert _switch(conn, agent_id, 2) == {"enabled": False}
    builtin = conn.execute(
        "SELECT json_extract(builtin_definition, '$.trajectory_judge')"
        " FROM agents WHERE id = ?",
        (agent_id,),
    ).fetchone()[0]
    assert json.loads(builtin) == {"enabled": False}
