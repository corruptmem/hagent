"""The records of the egress proxy (design-machine section 10).

A record has the time, the host, the port, the result and the bytes in each
direction. It never has a path, a query or a header.

A program in the machine can send requests in a loop. So two limits protect the
disk of the host:

- **The rate** (``Recorder``). In each minute, the first requests get a row each.
  The others of that minute get one row for each host, port and result, with a
  count. After a number of hosts, the rest gets one row with no host. Refused and
  other requests have their own limits: refused requests never hide the others.
- **The number of rows** of each agent (``write``), also apart.
"""

from __future__ import annotations

import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from hagent_app.storage.database import transaction

# - allowed: the proxy connected, and the request ended.
# - open: the connection is open for more than a minute, with its bytes so far.
#   It gets a second record when it ends.
# - closed: the app closed it: the operator removed the host, or the machine
#   stopped.
# - failed: the name or the connection gave an error.
# - not_listed: no entry of the allowlist covers the host and the port.
# - address: the name gave an address that is not public.
# - many_addresses: the name gave more addresses than the proxy checks.
# - limit: the bytes of the day are used up.
# - busy: too many open connections.
# - bad_request: the proxy could not read the request.
# - slowed: the machine sends too many requests, so they wait. One row stands for
#   the whole time, and it is no request.
type Result = Literal[
    "allowed",
    "open",
    "closed",
    "failed",
    "not_listed",
    "address",
    "many_addresses",
    "limit",
    "busy",
    "bad_request",
    "slowed",
]
REFUSED: frozenset[Result] = frozenset(
    {"not_listed", "address", "many_addresses", "limit", "busy", "bad_request"}
)
WINDOW_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class Row:
    at: str
    result: Result
    host: str | None
    port: int | None
    sent: int = 0
    received: int = 0
    count: int = 1

    @property
    def refused(self) -> bool:
        return self.result in REFUSED


class Recorder:
    """The rows of one agent before the database gets them. ``single`` is the
    number of rows of one request in a minute, ``hosts`` the number of rows
    with a count. Both count apart for refused and for other requests."""

    def __init__(
        self, single: int, hosts: int, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._single = single
        self._hosts = hosts
        self._clock = clock
        self._start = clock()
        self._used: Counter[bool] = Counter()
        self._rows: list[Row] = []
        self._merged: dict[tuple[str | None, int | None, Result], Row] = {}

    def add(self, row: Row) -> None:
        self._roll()
        if self._used[row.refused] < self._single:
            self._used[row.refused] += 1
            self._rows.append(row)
            return
        key = (row.host, row.port, row.result)
        if key not in self._merged and self._full(row.refused):
            key = (None, None, row.result)
        old = self._merged.get(key)
        if old is None:
            self._merged[key] = replace(row, host=key[0], port=key[1])
            return
        self._merged[key] = replace(
            old,
            sent=old.sent + row.sent,
            received=old.received + row.received,
            count=old.count + row.count,
        )

    def _full(self, refused: bool) -> bool:
        same = sum(r.refused == refused for r in self._merged.values())
        return same >= self._hosts

    def _roll(self, *, end: bool = False) -> None:
        now = self._clock()
        if not end and now - self._start < WINDOW_SECONDS:
            return
        self._start = now
        self._used.clear()
        self._rows += self._merged.values()
        self._merged.clear()

    def take(self, *, end: bool = False) -> list[Row]:
        """The rows for the database. ``end``: also the rows with a count of
        the minute that still runs."""
        self._roll(end=end)
        rows, self._rows = self._rows, []
        return rows


def used_bytes(conn: sqlite3.Connection, agent_id: str, day: str) -> int:
    """The bytes of the agent on ``day``, both directions together."""
    row = conn.execute(
        "SELECT sent + received FROM machine_egress_days"
        " WHERE agent_id = ? AND day = ?",
        (agent_id, day),
    ).fetchone()
    return 0 if row is None else int(row[0])


def write(
    conn: sqlite3.Connection,
    agent_id: str,
    rows: Sequence[Row],
    days: dict[str, tuple[int, int]],
    keep: int,
) -> None:
    """Add ``rows`` and the bytes of ``days`` (sent, received). Keep the newest
    ``keep`` refused and the newest ``keep`` other rows of the agent. A deleted
    agent gets no row: nothing would remove it again."""
    with transaction(conn):
        if not conn.execute(
            "SELECT 1 FROM agents WHERE id = ? AND deleted_at IS NULL", (agent_id,)
        ).fetchone():
            return
        conn.executemany(
            "INSERT INTO machine_egress (agent_id, at, result, refused, host, port,"
            " sent, received, count) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    agent_id,
                    r.at,
                    r.result,
                    int(r.refused),
                    r.host,
                    r.port,
                    r.sent,
                    r.received,
                    r.count,
                )
                for r in rows
            ],
        )
        for refused in {int(r.refused) for r in rows}:
            conn.execute(
                "DELETE FROM machine_egress WHERE agent_id = ?1 AND refused = ?2"
                " AND id <= (SELECT id FROM machine_egress WHERE agent_id = ?1"
                " AND refused = ?2 ORDER BY id DESC LIMIT 1 OFFSET ?3)",
                (agent_id, refused, keep),
            )
        conn.executemany(
            "INSERT INTO machine_egress_days (agent_id, day, sent, received)"
            " VALUES (?, ?, ?, ?) ON CONFLICT (agent_id, day) DO UPDATE SET"
            " sent = sent + excluded.sent, received = received + excluded.received",
            [(agent_id, day, *n) for day, n in days.items()],
        )


def records(
    conn: sqlite3.Connection,
    agent_id: str,
    limit: int,
    before: int | None = None,
    *,
    refused: bool | None = None,
) -> list[dict[str, Any]]:
    """The records of the agent, newest first."""
    rows = conn.execute(
        "SELECT id, at, result, host, port, sent, received, count"
        " FROM machine_egress WHERE agent_id = ?1 AND (?2 IS NULL OR id < ?2)"
        " AND (?3 IS NULL OR refused = ?3) ORDER BY id DESC LIMIT ?4",
        (agent_id, before, None if refused is None else int(refused), limit),
    )
    return [dict(r) for r in rows]
