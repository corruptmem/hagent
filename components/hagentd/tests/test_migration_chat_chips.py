"""TASK-292.13: the migration stores the chips of the older operator messages
whose declaration did not change since the send."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from hagent_app.storage import connect, migrate
from helpers.migrations import before

VERSION = 20261230165752

OPTIONS = [
    {
        "key": "mode",
        "type": "choice",
        "label": "Mode",
        "default": "a",
        "choices": [{"value": "a", "label": "Ask"}, {"value": "b", "label": "Plan"}],
    },
    {"key": "dry", "type": "toggle", "label": "Dry run", "default": False},
    {"key": "net", "type": "toggle", "label": "Network", "default": True},
]


def _item(
    conn: sqlite3.Connection, data: dict[str, Any], *, cause: str = "operator"
) -> int:
    cursor = conn.execute(
        "INSERT INTO machine_inbox (agent_id, kind, cause, cause_text, state,"
        " trace_id, span_id, data, created_at, updated_at)"
        " VALUES ('a', 'message', ?, 'x', 'acked', 't', 's', ?, 'now', 'now')",
        (cause, json.dumps(data)),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def _data(conn: sqlite3.Connection, ident: int) -> dict[str, Any]:
    row = conn.execute("SELECT data FROM machine_inbox WHERE id = ?", (ident,))
    found: dict[str, Any] = json.loads(row.fetchone()[0])
    return found


def test_the_migration_stores_the_chips_of_older_messages(tmp_path: Path) -> None:
    conn = connect(":memory:")
    migrate(conn, before(tmp_path, VERSION))
    conn.execute(
        "INSERT INTO machine_options (agent_id, options, version, updated_at)"
        " VALUES ('a', ?, 3, 'now')",
        (json.dumps(OPTIONS),),
    )
    sent = {"text": "go", "options": {"mode": "b", "dry": True, "net": True}}
    same = _item(conn, {**sent, "options_version": 3})
    plain = _item(
        conn,
        {"options": {"mode": "a", "net": False}, "options_version": 3},
    )
    older = _item(conn, {**sent, "options_version": 2})
    other = _item(conn, {**sent, "options_version": 3}, cause="outside")
    conn.commit()

    migrate(conn)

    assert _data(conn, same) == {
        **sent,
        "options_version": 3,
        "chips": [
            {"key": "mode", "label": "Mode", "value_label": "Plan"},
            {"key": "dry", "label": "Dry run", "value_label": "On"},
        ],
    }
    assert _data(conn, plain)["chips"] == [
        {"key": "net", "label": "Network", "value_label": "Off"}
    ]
    # The labels of the send are not known.
    assert "chips" not in _data(conn, older)
    assert "chips" not in _data(conn, other)
