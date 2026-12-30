"""The write history of managed outputs (table ``output_writes``, TASK-111).

Terms:

- **Write**: one value that a writer sent for one output. A live write
  goes to HA. A **shadow write** is a row of the removed shadow mode: no
  value reached HA. The app writes no such row now.
- **Confirmation**: a live write of the current value with the same
  attributes. It does not change the value in HA, but it counts as a write
  of the output (TASK-108).
- **Attributes** (TASK-152): the flat object of state attributes that a
  write carries. Each row keeps them; an empty object is stored as NULL.
- **Unit** (TASK-282): the unit that the output had at the write. Each row keeps
  it, because the unit of the output can change later. The empty text is an
  output with no unit. NULL is a row from before TASK-282: nobody knows its unit.

The outputs component writes the live rows in the transaction of the
value. Each insert keeps at most ``MAX_ROWS_PER_OUTPUT`` rows for the output and the
kind of write (live or shadow), so the table cannot grow without a bound.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from hagent_app import json_text
from hagent_app.entities import units as entity_units

MAX_ROWS_PER_OUTPUT = 2000
MAX_PAGE = 500
DEFAULT_PAGE = 100

_COLUMNS = (
    "id, agent_id, key, invocation_id, written_at, value, shadow, changed, attributes,"
    " unit"
)
# One write: (key, value, changed) or (key, value, changed, attributes).
WriteItem = tuple[str, Any, bool] | tuple[str, Any, bool, Mapping[str, Any] | None]


@dataclass(frozen=True, slots=True)
class Write:
    """One row of ``output_writes``."""

    id: int
    agent_id: str
    key: str
    invocation_id: str | None
    written_at: str
    value: Any
    shadow: bool
    changed: bool
    attributes: dict[str, Any] = field(default_factory=dict)
    # "" is no unit. None is a unit that nobody recorded.
    unit: str | None = None

    def public(self) -> dict[str, Any]:
        """The JSON form of the management API."""
        return {
            "id": self.id,
            "key": self.key,
            "invocation_id": self.invocation_id,
            "written_at": self.written_at,
            "value": self.value,
            "attributes": dict(self.attributes),
            "shadow": self.shadow,
            "changed": self.changed,
            **({} if self.unit is None else {"unit": self.unit or None}),
        }


def _row(row: sqlite3.Row | tuple[Any, ...]) -> Write:
    (
        item_id,
        agent_id,
        key,
        invocation_id,
        at,
        value,
        shadow,
        changed,
        attributes,
        unit,
    ) = tuple(row)
    return Write(
        int(item_id),
        agent_id,
        key,
        invocation_id,
        at,
        None if value is None else json.loads(value),
        bool(shadow),
        bool(changed),
        {} if attributes is None else json.loads(attributes),
        unit,
    )


def record(  # noqa: PLR0913 - one argument for each column
    conn: sqlite3.Connection,
    *,
    agent_id: str,
    writes: Iterable[WriteItem],
    invocation_id: str | None,
    written_at: str,
    shadow: bool,
    units: Mapping[str, str | None] | None = None,
    keep: int = MAX_ROWS_PER_OUTPUT,
) -> None:
    """Store one row for each ``(key, value, changed[, attributes])`` and
    drop the rows of each key past ``keep``. ``units`` maps a key to the unit
    of its value, ``None`` for no unit. The row of a key that is not in it has
    no recorded unit. The caller holds the transaction."""
    keys: set[str] = set()
    for item in writes:
        key, value, changed = item[0], item[1], item[2]
        attributes = item[3] if len(item) > 3 else None  # noqa: PLR2004
        # Two spellings of one unit are one unit in the history.
        unit = (
            entity_units.scale_name(units[key]) or ""
            if units is not None and key in units
            else None
        )
        keys.add(key)
        conn.execute(
            "INSERT INTO output_writes (agent_id, key, invocation_id, written_at,"
            " value, shadow, changed, attributes, unit)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                agent_id,
                key,
                invocation_id,
                written_at,
                None if value is None else json_text.dumps(value, sort_keys=True),
                int(shadow),
                int(changed or shadow),
                json_text.dumps(dict(attributes), sort_keys=True)
                if attributes
                else None,
                unit,
            ),
        )
    for key in keys:
        conn.execute(
            "DELETE FROM output_writes WHERE agent_id = ? AND key = ? AND shadow = ?"
            " AND id <= (SELECT id FROM output_writes WHERE agent_id = ?"
            " AND key = ? AND shadow = ? ORDER BY id DESC LIMIT 1 OFFSET ?)",
            (agent_id, key, int(shadow), agent_id, key, int(shadow), keep),
        )


def latest(
    conn: sqlite3.Connection, agent_id: str, key: str, *, shadow: bool
) -> Write | None:
    """The newest write of the output in one mode, or ``None``."""
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM output_writes"  # noqa: S608
        " WHERE agent_id = ? AND key = ? AND shadow = ? ORDER BY id DESC LIMIT 1",
        (agent_id, key, int(shadow)),
    ).fetchone()
    return None if row is None else _row(row)


def page(  # noqa: PLR0913 - the filters of one page
    conn: sqlite3.Connection,
    agent_id: str,
    key: str,
    *,
    shadow: bool | None = None,
    before: int | None = None,
    limit: int = DEFAULT_PAGE,
) -> list[Write]:
    """The writes of one output, newest first, below the ID ``before``."""
    sql = f"SELECT {_COLUMNS} FROM output_writes WHERE agent_id = ? AND key = ?"  # noqa: S608
    params: list[Any] = [agent_id, key]
    if shadow is not None:
        sql += " AND shadow = ?"
        params.append(int(shadow))
    if before is not None:
        sql += " AND id < ?"
        params.append(before)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(limit, MAX_PAGE)))
    return [_row(r) for r in conn.execute(sql, params)]


def delete(conn: sqlite3.Connection, agent_id: str, key: str) -> None:
    """Delete the history of one output."""
    conn.execute(
        "DELETE FROM output_writes WHERE agent_id = ? AND key = ?", (agent_id, key)
    )


def delete_agent(conn: sqlite3.Connection, agent_id: str) -> None:
    """Delete the history of each output of the agent."""
    conn.execute("DELETE FROM output_writes WHERE agent_id = ?", (agent_id,))


def recent_ids(
    conn: sqlite3.Connection, agent_id: str, key: str, since: str
) -> list[int]:
    """Walk only the index range of this output, newest first."""
    return [
        row[0]
        for row in conn.execute(
            "SELECT id FROM output_writes WHERE agent_id=? AND key=? AND written_at>=?"
            " ORDER BY id DESC LIMIT ?",
            (agent_id, key, since, MAX_ROWS_PER_OUTPUT),
        )
    ]


def by_ids(conn: sqlite3.Connection, agent_id: str, ids: list[int]) -> list[Write]:
    """Fetch one small batch by primary key. A prune can remove a row."""
    # NOT INDEXED leaves rowid lookups available. Otherwise SQLite can
    # scan the whole agent range of a secondary index for every page.
    slots = ",".join("?" for _ in ids)
    return [
        _row(row)
        for row in conn.execute(
            f"SELECT {_COLUMNS} FROM output_writes NOT INDEXED"  # noqa: S608
            f" WHERE id IN ({slots}) AND agent_id=? ORDER BY id DESC",
            (*ids, agent_id),
        )
    ]
