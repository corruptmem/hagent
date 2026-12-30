"""The way back over the migration of TASK-293.5: the older release refuses the
definition field ``machine.provider_tools``."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hagent_app.storage import connect, migrate
from helpers.agents import definition, old_agent
from helpers.migrations import before

VERSION = 20261230182127
REVERT = (
    Path(__file__).resolve().parents[1]
    / "src/hagent_app/storage/revert/20261230182127_provider_call_searches.sql"
)
TOOLS = ["web_search"]


def _columns(conn: sqlite3.Connection) -> list[str]:
    return [r["name"] for r in conn.execute("PRAGMA table_info(provider_calls)")]


def _definition(conn: sqlite3.Connection, agent_id: str) -> dict[str, object]:
    row = conn.execute(
        "SELECT definition FROM agent_versions WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    found: dict[str, object] = json.loads(row["definition"])
    return found


def test_the_older_release_can_read_each_agent_after_the_revert(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, VERSION))
    old = _columns(conn)
    migrate(conn)
    plain = old_agent(conn, definition(name="Plain")).id
    tools = old_agent(conn, definition(name="Tools")).id
    with conn:
        conn.execute(
            "UPDATE agent_versions SET definition ="
            " json_set(definition, '$.machine.provider_tools', json(?))"
            " WHERE agent_id = ?",
            (json.dumps(TOOLS), tools),
        )
    wanted = {agent: _definition(conn, agent) for agent in (plain, tools)}
    machine = wanted[tools]["machine"]
    assert isinstance(machine, dict)
    assert machine.pop("provider_tools") == TOOLS

    conn.executescript(REVERT.read_text())
    assert {agent: _definition(conn, agent) for agent in wanted} == wanted
    assert _columns(conn) == old
    # A later upgrade adds the column again.
    migrate(conn)
    assert _columns(conn) == [*old, "web_searches"]
    conn.close()
