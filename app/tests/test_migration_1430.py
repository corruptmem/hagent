"""Migration 1430: the declarations of code agents (task-66.6).

The test builds a database at migration 1420 with an agent, a schedule and
a subscription of the self tools. Then it applies migration 1430 and checks
that each item stays with its values and has no declared ID, that the
store reads and writes a declared ID, that one agent cannot hold two items
of one kind with the same declared ID, and that the table of the last valid
version works. The checks of 1430 run on the schema before migration
20261205122555 (TASK-160); the end applies it too: a schedule and a
subscription with one declared ID become two triggers with two IDs.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import store
from hagent_app.code.agent_toml import Declarations, parse
from hagent_app.code.declarations import get_last_valid
from hagent_app.scheduler import store as sched_store
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent

NOW = "2026-11-28T00:00:00+00:00"
DEFINITION = {
    "name": "Coder",
    "kind": "code",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}


TRIGGERS = 20261205122555
# The kinds of the items before TASK-160 (the store types name only
# ``trigger`` now).
SCHEDULE: Any = "schedule"
SUBSCRIPTION: Any = "subscription"


def _source(path: Path, name: str, last: int) -> Path:
    folder = path.parent / name
    folder.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name.split("_")[0]) <= last:
            (folder / item.name).write_text(item.read_text())
    return folder


def _db_at_1420(path: Path) -> sqlite3.Connection:
    conn = connect(path)
    migrate(conn, _source(path, "early", 1420))
    return conn


def test_the_items_stay_and_take_a_declared_id(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    conn = _db_at_1420(path)
    agent = old_agent(conn, store.parse_definition(json.dumps(DEFINITION)))
    for item_id, kind, spec in (
        ("s1", "schedule", {"type": "cron", "cron": "0 4 * * *"}),
        ("s2", "subscription", {"entity_ids": ["sensor.a"]}),
    ):
        conn.execute(
            "INSERT INTO scheduler_items (id, agent_id, kind, spec, enabled, run_at,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, 1, NULL, ?, ?)",
            (item_id, agent.id, kind, json.dumps(spec), NOW, NOW),
        )
    conn.commit()
    before = [
        tuple(r) for r in conn.execute("SELECT * FROM scheduler_items ORDER BY id")
    ]
    migrate(conn, _source(path, "before_triggers", TRIGGERS - 1))
    rows = conn.execute("SELECT * FROM scheduler_items ORDER BY id").fetchall()
    assert [tuple(r)[:-1] for r in rows] == before
    assert [r["declared_id"] for r in rows] == [None, None]
    items = sched_store.list_items(conn, agent_id=agent.id)
    assert [(i.id, i.declared_id) for i in items] == [("s1", None), ("s2", None)]

    tick = sched_store.insert_item(
        conn,
        agent_id=agent.id,
        kind=SCHEDULE,
        spec={"type": "interval", "every_seconds": 300},
        run_at=None,
        limit=20,
        now=NOW,
        declared_id="tick",
    )
    conn.commit()
    got = sched_store.get_item(conn, tick.id)
    assert got is not None
    assert got.declared_id == "tick"
    assert got == tick
    with pytest.raises(sqlite3.IntegrityError):
        sched_store.insert_item(
            conn,
            agent_id=agent.id,
            kind=SCHEDULE,
            spec={"type": "interval", "every_seconds": 600},
            run_at=None,
            limit=20,
            now=NOW,
            declared_id="tick",
        )
    # The same declared ID of another kind is another item.
    sched_store.insert_item(
        conn,
        agent_id=agent.id,
        kind=SUBSCRIPTION,
        spec={"entity_ids": ["sensor.a"]},
        run_at=None,
        limit=20,
        now=NOW,
        declared_id="tick",
    )

    assert get_last_valid(conn, agent.id) is None
    decl = parse(b'entry = "agent:handle"\ninvocation = "typed"\n')
    assert isinstance(decl, Declarations)
    conn.execute(
        "INSERT INTO code_declarations (agent_id, sha256, data, applied_at)"
        " VALUES (?, ?, ?, ?)",
        (agent.id, decl.sha256, json.dumps(decl.to_data()), NOW),
    )
    assert get_last_valid(conn, agent.id) == decl
    conn.commit()

    # TASK-160: one ID space for the triggers of an agent.
    migrate(conn, default_source())
    declared = {
        r["declared_id"]: r["kind"]
        for r in conn.execute(
            "SELECT declared_id, kind FROM scheduler_items WHERE declared_id"
            " IS NOT NULL"
        )
    }
    assert declared == {"tick": "trigger", "tick_event": "trigger"}
    conn.close()
