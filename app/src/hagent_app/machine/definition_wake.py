"""The ``definition_changed`` wake of a machine agent (design-machine section
11.1).

The **mark** of an agent is the last definition version that the app compared
for a wake. It is a database row, so a restart loses no change. ``put_wake``
compares each version after the mark with the version before it. So two edits
in a short time give one wake with the fields of both.

A version that an approved harness request made gives no wake: the
``request_decision`` item tells the agent about it.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from itertools import pairwise

from hagent_app.agents.definition import AgentDefinition
from hagent_app.harness.kinds import MACHINE
from hagent_app.machine.inbox import insert_item
from hagent_app.storage.database import transaction

EVENT = "definition_changed"
# The app reads these fields for a machine agent, but no route and no file of
# the machine shows them. The agent can do nothing with such a change.
_UNSEEN = frozenset({"concurrency", "on_failure", "machine"})
# The top-level fields that wake the agent: the rows of the definition view
# and the fields of the harness, without ``_UNSEEN`` (design-machine section
# 5.9). ``instructions`` is not a field of the machine path. The harness also
# reads ``result``, but each invocation item carries the result type, so a
# change of it needs no wake.
WAKE_FIELDS = (
    frozenset(
        path.partition(".")[0]
        for path in (*(MACHINE.shown_fields or ()), *MACHINE.definition_fields)
    )
    - _UNSEEN
)


def _changed_fields(
    conn: sqlite3.Connection, agent_id: str, mark: int, version: int
) -> list[str]:
    """The fields of ``WAKE_FIELDS`` that a version after ``mark`` changed,
    up to ``version``."""
    rows = conn.execute(
        "SELECT definition, request_id FROM agent_versions WHERE agent_id = ?"
        " AND version BETWEEN ? AND ? ORDER BY version",
        (agent_id, mark, version),
    ).fetchall()
    data = [
        AgentDefinition.from_json(r["definition"]).model_dump(
            mode="json", by_alias=True
        )
        for r in rows
    ]
    found: set[str] = set()
    for (before, after), row in zip(pairwise(data), rows[1:], strict=True):
        if row["request_id"] is None:
            found |= {k for k in WAKE_FIELDS if before.get(k) != after.get(k)}
    return sorted(found)


def put_wake(
    conn: sqlite3.Connection, agent_id: str, version: int, now: datetime
) -> bool:
    """Put one wake for the changes after the mark, up to ``version``, and
    move the mark. Return true when a wake went into the inbox. One
    transaction holds both, so two calls never put the same change twice. A
    full inbox raises ``InboxError`` and keeps the mark: the next call tries
    again."""
    with transaction(conn):
        row = conn.execute(
            "SELECT version FROM machine_wake_marks WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        mark = 1 if row is None else int(row["version"])
        if version <= mark:
            return False
        fields = _changed_fields(conn, agent_id, mark, version)
        if fields:
            event = {"event": EVENT, "version": version, "fields": fields}
            insert_item(
                conn, agent_id, "wake", "app", "The definition changed", event, now=now
            )
        conn.execute(
            "INSERT INTO machine_wake_marks (agent_id, version) VALUES (?, ?)"
            " ON CONFLICT (agent_id) DO UPDATE SET version = excluded.version",
            (agent_id, version),
        )
        return bool(fields)
