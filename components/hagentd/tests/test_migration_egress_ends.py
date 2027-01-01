"""The way back over the migration of TASK-293.16: the older release refuses the
definition field ``machine.egress_ends``, and it would keep each host open."""

from __future__ import annotations

import json
from pathlib import Path

from hagent_app.storage import connect, migrate
from helpers.agents import definition, old_agent

VERSION = 20261230204247
REVERT = (
    Path(__file__).resolve().parents[1]
    / f"src/hagent_app/storage/revert/{VERSION}_egress_ends.sql"
)
HOSTS = ["b.example:443", "a.example:443", "*.c.example:80"]


def test_the_revert_of_the_standard_list_keeps_the_own_hosts(tmp_path: Path) -> None:
    """TASK-321: the older release refuses ``machine.egress_standard`` too."""
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn)
    machine = {"egress": HOSTS, "egress_standard": True}
    agent = old_agent(conn, definition(name="On", kind="machine", machine=machine))
    bad = old_agent(conn, definition(name="Bad", kind="machine"))
    with conn:
        conn.execute(
            "UPDATE agent_versions SET definition = '{bad' WHERE agent_id = ?",
            (bad.id,),
        )
    revert = REVERT.with_name("20270101184258_egress_standard.sql")
    conn.executescript(revert.read_text())
    kept = "SELECT definition FROM agent_versions WHERE agent_id = ?"
    assert conn.execute(kept, (bad.id,)).fetchone()[0] == "{bad"
    marker = "SELECT 1 FROM schema_migrations WHERE version = 20270101184258"
    assert conn.execute(marker).fetchone() is None
    (found,) = conn.execute(
        "SELECT json_extract(definition, '$.machine') FROM agent_versions"
        " WHERE agent_id = ?",
        (agent.id,),
    ).fetchone()
    assert "egress_standard" not in json.loads(found)
    assert json.loads(found)["egress"] == HOSTS
    conn.close()


def test_the_revert_leaves_only_the_hosts_with_no_end(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn)
    plain = {"egress": HOSTS}
    ends = {"a.example:443": "2026-12-31T00:00:00Z"}
    agents = {
        old_agent(conn, definition(name="Plain")).id: (plain, HOSTS),
        old_agent(conn, definition(name="Ends")).id: (
            {"egress": HOSTS, "egress_ends": ends},
            [HOSTS[0], HOSTS[2]],
        ),
        old_agent(conn, definition(name="One")).id: (
            {"egress": HOSTS[1:2], "egress_ends": ends},
            [],
        ),
    }
    with conn:
        for agent, (machine, _) in agents.items():
            conn.execute(
                "UPDATE agent_versions SET definition ="
                " json_set(definition, '$.machine', json(?)) WHERE agent_id = ?",
                (json.dumps(machine), agent),
            )
    conn.executescript(REVERT.read_text())
    for agent, (_, wanted) in agents.items():
        row = conn.execute(
            "SELECT json_extract(definition, '$.machine') AS machine"
            " FROM agent_versions WHERE agent_id = ?",
            (agent,),
        ).fetchone()
        assert json.loads(row["machine"]) == {"egress": wanted}
    # A later upgrade runs the migration again.
    query = "SELECT 1 FROM schema_migrations WHERE version = ?"
    assert conn.execute(query, (VERSION,)).fetchone() is None
    migrate(conn)
    assert conn.execute(query, (VERSION,)).fetchone() is not None
    conn.close()
