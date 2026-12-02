"""The staleness rule of required outputs (TASK-126).

Terms:

- **Required output**: an output of a code agent that ``agent.toml`` does
  not mark ``required = false``. Each other output is **optional**.
- **Staleness duration**: the most seconds between two writes of a
  required output: its own ``stale_after_seconds``, else the one of the
  ``[freshness]`` table (default 300).
- **Last write**: the newest write of the output in the mode of the agent
  (live or shadow). A live confirmation (the same value sent again) counts.
  With no write, the time when the output was created counts, so a new
  output gets the full duration.
- **Stale**: the last write is older than the staleness duration.

The Outputs tab (``overview``) and the periodic check of the wake service
use this one rule.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from hagent_app.outputs import history
from hagent_app.outputs.store import OutputRow, list_for


@dataclass(frozen=True, slots=True)
class StaleOutput:
    """One required output that is stale. ``since`` is the time of its last
    write (or of its creation), ``seconds`` its staleness duration."""

    key: str
    since: str
    seconds: int


def last_write_at(
    conn: sqlite3.Connection, row: OutputRow, *, shadow: bool
) -> str | None:
    """The time of the last write of ``row`` in one mode, or ``None``. A
    live value from before the write history counts by its output row."""
    last = history.latest(conn, row.agent_id, row.key, shadow=shadow)
    if last is not None:
        return last.written_at
    if shadow:
        return None
    return row.last_confirmed or row.value_at


def is_stale(at: str, seconds: int, now: datetime) -> bool:
    """True if the write at ``at`` is older than ``seconds`` at ``now``. A
    time with no zone counts as UTC."""
    when = datetime.fromisoformat(at)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return (now - when).total_seconds() > seconds


def stale_outputs(
    conn: sqlite3.Connection,
    agent_id: str,
    required: Mapping[str, int],
    *,
    shadow: bool,
    now: datetime,
) -> list[StaleOutput]:
    """The required outputs of the agent that are stale, by key. An output
    that ``agent.toml`` declares and the app did not create yet does not
    count."""
    found = []
    for row in list_for(conn, agent_id):
        seconds = required.get(row.key)
        if seconds is None:
            continue
        since = last_write_at(conn, row, shadow=shadow) or row.created_at
        if is_stale(since, seconds, now):
            found.append(StaleOutput(row.key, since, seconds))
    return sorted(found, key=lambda s: s.key)
