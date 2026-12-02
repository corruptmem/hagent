"""The write history of managed outputs (table ``output_writes``, TASK-111).

Terms:

- **Write**: one value that a writer sent for one output. A live write
  goes to HA. A **shadow write** is a would-be write of a code agent in
  shadow mode: no value reaches HA.
- **Confirmation**: a live write of the current value. It does not change
  the value in HA, but it counts as a write of the output (TASK-108).

The outputs component writes the live rows in the transaction of the
value. The shadow log writes the shadow rows with its own rows. Each
insert keeps at most ``MAX_ROWS_PER_OUTPUT`` rows for the output and the
mode (live or shadow), so the table cannot grow without a bound.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from hagent_app import json_text

MAX_ROWS_PER_OUTPUT = 2000
MAX_PAGE = 500
DEFAULT_PAGE = 100

_COLUMNS = "id, agent_id, key, invocation_id, written_at, value, shadow, changed"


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

    def public(self) -> dict[str, Any]:
        """The JSON form of the management API."""
        return {
            "id": self.id,
            "key": self.key,
            "invocation_id": self.invocation_id,
            "written_at": self.written_at,
            "value": self.value,
            "shadow": self.shadow,
            "changed": self.changed,
        }


def _row(row: sqlite3.Row | tuple[Any, ...]) -> Write:
    item_id, agent_id, key, invocation_id, at, value, shadow, changed = tuple(row)
    return Write(
        int(item_id),
        agent_id,
        key,
        invocation_id,
        at,
        None if value is None else json.loads(value),
        bool(shadow),
        bool(changed),
    )


def record(  # noqa: PLR0913 - one argument for each column
    conn: sqlite3.Connection,
    *,
    agent_id: str,
    writes: Iterable[tuple[str, Any, bool]],
    invocation_id: str | None,
    written_at: str,
    shadow: bool,
    keep: int = MAX_ROWS_PER_OUTPUT,
) -> None:
    """Store one row for each ``(key, value, changed)`` and drop the rows
    of each key past ``keep``. The caller holds the transaction."""
    keys: set[str] = set()
    for key, value, changed in writes:
        keys.add(key)
        conn.execute(
            "INSERT INTO output_writes (agent_id, key, invocation_id, written_at,"
            " value, shadow, changed) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                agent_id,
                key,
                invocation_id,
                written_at,
                None if value is None else json_text.dumps(value, sort_keys=True),
                int(shadow),
                int(changed or shadow),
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


def unchanged_since(
    conn: sqlite3.Connection, agent_id: str, key: str, last: Write
) -> str | None:
    """The time of the oldest write of the current value of the output in
    the mode of ``last``: the first write after the newest write with
    another value. ``None`` for a write from before the history (ID 0).

    The history keeps a bound of rows, so the time can be later than the
    true start of the value. The query uses the index of the output and
    reads at most the rows of the bound."""
    if last.id == 0:
        return None
    mode = (agent_id, key, int(last.shadow))
    row = conn.execute(
        "SELECT written_at FROM output_writes"
        " WHERE agent_id = ? AND key = ? AND shadow = ? AND id <= ? AND id > COALESCE("
        "(SELECT id FROM output_writes WHERE agent_id = ? AND key = ? AND shadow = ?"
        " AND id < ? AND value IS NOT (SELECT value FROM output_writes WHERE id = ?)"
        " ORDER BY id DESC LIMIT 1), 0)"
        " ORDER BY id LIMIT 1",
        (*mode, last.id, *mode, last.id, last.id),
    ).fetchone()
    return None if row is None else str(row[0])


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
