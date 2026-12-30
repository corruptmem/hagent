"""The rows of the planned shutdowns (TASK-288, design-machine section 22.2).

Each function takes an open connection and runs in the transaction of its caller.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

type State = Literal["planned", "stopping", "maintenance", "ended", "cancelled"]
type Origin = Literal["ui", "host"]

_OPEN = "SELECT * FROM shutdowns WHERE state IN ('planned', 'stopping', 'maintenance')"


@dataclass(frozen=True, slots=True)
class Shutdown:
    """One planned stop of the agents."""

    id: str
    state: State
    origin: Origin
    by_id: str | None
    by_name: str | None
    reason: str | None
    prepare_seconds: int
    expected_seconds: int
    created_at: str
    stops_at: str
    closed_at: str | None
    reached_at: str | None
    ended_at: str | None

    @property
    def closed(self) -> bool:
        """No agent can start now."""
        return self.state in {"stopping", "maintenance"}

    def seconds(self) -> int | None:
        """The real length: from the first moment in which no agent could start."""
        if self.closed_at is None or self.ended_at is None:
            return None
        length = moment(self.ended_at) - moment(self.closed_at)
        return max(0, round(length.total_seconds()))


@dataclass(frozen=True, slots=True)
class Part:
    """What the app knows about one agent in one shutdown."""

    agent_id: str
    notice: int | None
    notice_state: str | None
    ready_at: str | None
    note: str | None
    ran: bool
    wants: bool
    # The agent at ``closed_at``: could it run, and its definition version. No
    # version: the row, or the agent, is newer.
    was_on: bool
    version: int | None


def moment(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _shutdown(row: sqlite3.Row | None) -> Shutdown | None:
    return None if row is None else Shutdown(**dict(row))


def open_shutdown(conn: sqlite3.Connection) -> Shutdown | None:
    return _shutdown(conn.execute(_OPEN).fetchone())


def last_shutdown(conn: sqlite3.Connection) -> Shutdown | None:
    """The newest shutdown that is over."""
    return _shutdown(
        conn.execute(
            "SELECT * FROM shutdowns WHERE state IN ('ended', 'cancelled')"
            " ORDER BY ended_at DESC LIMIT 1"
        ).fetchone()
    )


def insert(conn: sqlite3.Connection, shutdown: Shutdown) -> None:
    conn.execute(
        "INSERT INTO shutdowns (id, state, origin, by_id, by_name, reason,"
        " prepare_seconds, expected_seconds, created_at, stops_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            shutdown.id,
            shutdown.state,
            shutdown.origin,
            shutdown.by_id,
            shutdown.by_name,
            shutdown.reason,
            shutdown.prepare_seconds,
            shutdown.expected_seconds,
            shutdown.created_at,
            shutdown.stops_at,
        ),
    )


# The column that holds the time of each change.
_TIMES: Mapping[State, str] = {
    "stopping": "closed_at",
    "maintenance": "reached_at",
    "ended": "ended_at",
    "cancelled": "ended_at",
}


def move(
    conn: sqlite3.Connection,
    shutdown_id: str,
    before: Iterable[State],
    after: State,
    at: str,
) -> bool:
    """Change the state when it is one of ``before``."""
    states = list(before)
    done = conn.execute(
        f"UPDATE shutdowns SET state = ?, {_TIMES[after]} = ?"  # noqa: S608 - fixed column names
        f" WHERE id = ? AND state IN ({', '.join('?' * len(states))})",
        (after, at, shutdown_id, *states),
    )
    return done.rowcount == 1


def parts(conn: sqlite3.Connection, shutdown_id: str) -> dict[str, Part]:
    rows = conn.execute(
        "SELECT p.agent_id, p.notice, i.state AS notice_state, p.ready_at, p.note,"
        " p.ran, p.wants, p.was_on, p.version FROM shutdown_agents p"
        " LEFT JOIN machine_inbox i ON i.id = p.notice WHERE p.shutdown_id = ?",
        (shutdown_id,),
    )
    return {
        str(r["agent_id"]): Part(
            r["agent_id"],
            r["notice"],
            r["notice_state"],
            r["ready_at"],
            r["note"],
            bool(r["ran"]),
            bool(r["wants"]),
            bool(r["was_on"]),
            r["version"],
        )
        for r in rows
    }


def put(
    conn: sqlite3.Connection, shutdown_id: str, agent_id: str, values: Mapping[str, Any]
) -> None:
    """Write some columns of the row of an agent. The names are fixed in the code."""
    names = list(values)
    conn.execute(
        f"INSERT INTO shutdown_agents (shutdown_id, agent_id, {', '.join(names)})"  # noqa: S608
        f" VALUES (?, ?, {', '.join('?' * len(names))})"
        " ON CONFLICT (shutdown_id, agent_id) DO UPDATE SET"
        f" {', '.join(f'{n} = excluded.{n}' for n in names)}",
        (shutdown_id, agent_id, *values.values()),
    )
