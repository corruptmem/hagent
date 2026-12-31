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
from typing import Any

from hagent_app.agents.store import load_definition
from hagent_app.harness.kinds import MACHINE
from hagent_app.machine.inbox import insert_item
from hagent_app.storage.database import transaction

EVENT = "definition_changed"
# The app reads these fields for a machine agent, but no route and no file of
# the machine shows them. The agent can do nothing with such a change.
# ``machine.limits`` (TASK-210.30) changes the machine itself: the agent sees the
# new memory, CPU and disk in the machine.
# ``machine.repos`` (TASK-241.7) holds the remotes of the mirrors: the app
# pushes them; the machine never reads them.
_UNSEEN = frozenset(
    {
        "concurrency",
        "on_failure",
        "machine.notify_critical",
        "machine.limits",
        "machine.repos",
    }
)
# The fields of this section have different readers, so each one counts alone,
# for example ``machine.egress``.
_SECTION = "machine"
# The daily budget. A change of it alone wakes nobody and makes no version of
# the machine: the files and ``GET /self`` give the new value, and an agent that
# waits for a budget reads ``GET /self`` (design-machine section 11.1).
BUDGET = "budget"
# The choices of the operator for the template. The program of the agent looks at
# ``template.json`` by itself, so a change of them alone wakes nobody (TASK-297).
TEMPLATE = "machine.template"


def _field(path: str) -> str:
    """The name of the field of ``path`` in a wake: the top-level field, or
    ``machine.<field>``."""
    top, _, rest = path.partition(".")
    return f"{top}.{rest.partition('.')[0]}" if top == _SECTION else top


# The fields that wake the agent: the rows of the definition view
# and the fields of the harness, without ``_UNSEEN`` and the budget
# (design-machine section 5.9). ``instructions`` is not a field of the machine
# path. The harness also reads ``result``, but each invocation item carries the
# result type, so a change of it needs no wake.
WAKE_FIELDS = (
    frozenset(
        _field(path)
        for path in (*(MACHINE.shown_fields or ()), *MACHINE.definition_fields)
    )
    - _UNSEEN
    - {BUDGET}
)


def compared_version(conn: sqlite3.Connection, agent_id: str) -> int:
    """The mark of the agent. Without a mark: the first version."""
    row = conn.execute(
        "SELECT version FROM machine_wake_marks WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    return 1 if row is None else int(row["version"])


def _fields(data: dict[str, Any]) -> dict[str, Any]:
    section = data.pop(_SECTION, {})
    return data | {f"{_SECTION}.{key}": value for key, value in section.items()}


def changed_fields(
    conn: sqlite3.Connection,
    agent_id: str,
    mark: int,
    version: int,
    *,
    requests: bool = True,
) -> set[str]:
    """The fields (``_field``) that a version after ``mark`` changed, up to
    ``version``. With ``requests`` false, the versions of approved harness
    requests do not count."""
    rows = conn.execute(
        "SELECT definition, request_id FROM agent_versions WHERE agent_id = ?"
        " AND version BETWEEN ? AND ? ORDER BY version",
        (agent_id, mark, version),
    ).fetchall()
    data = []
    for row in rows:
        # A version that does not load never ran (TASK-292.20).
        definition = load_definition(row["definition"])
        if definition is not None:
            fields = _fields(definition.model_dump(mode="json", by_alias=True))
            data.append((fields, row["request_id"]))
    found: set[str] = set()
    for (before, _), (after, request_id) in pairwise(data):
        if requests or request_id is None:
            found |= {
                k for k in before.keys() | after.keys() if before.get(k) != after.get(k)
            }
    return found


def put_wake(
    conn: sqlite3.Connection, agent_id: str, version: int, now: datetime
) -> bool:
    """Put one wake for the changes after the mark, up to ``version``, and
    move the mark. Return true when a wake went into the inbox. One
    transaction holds both, so two calls never put the same change twice. A
    full inbox raises ``InboxError`` and keeps the mark: the next call tries
    again."""
    with transaction(conn):
        mark = compared_version(conn, agent_id)
        if version <= mark:
            return False
        changed = changed_fields(conn, agent_id, mark, version, requests=False)
        fields = sorted(changed & WAKE_FIELDS)
        put = bool(fields) and fields != [TEMPLATE]
        if put:
            event = {"event": EVENT, "version": version, "fields": fields}
            insert_item(
                conn, agent_id, "wake", "app", "The definition changed", event, now=now
            )
        conn.execute(
            "INSERT INTO machine_wake_marks (agent_id, version) VALUES (?, ?)"
            " ON CONFLICT (agent_id) DO UPDATE SET version = excluded.version",
            (agent_id, version),
        )
        return put
