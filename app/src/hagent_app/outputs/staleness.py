"""The staleness rule of required outputs (TASK-126).

Terms:

- **Required output**: an output of a code agent that ``agent.toml`` does
  not mark ``required = false``. Each other output is **optional**.
- **Staleness duration**: the most seconds between two writes of a
  required output: its own ``stale_after_seconds``, else the one of the
  ``[freshness]`` table (default 300).
- **Last write**: the newest write of the output. A confirmation (the
  same value sent again) counts. A code agent sets its outputs for real in
  live and in shadow mode (TASK-150), so the mode of the agent does not
  change the rule. A shadow write from before TASK-150 (a would-be write)
  counts too. With no write, the time when the output was created counts,
  so a new output gets the full duration. The count of a staleness
  duration starts at the latest of the last write and the creation of the
  output.
- **Recovery**: the end of the grace time after the last HA outage
  (TASK-136). The periodic check of the wake service passes it as
  ``floor``: the invocations that write the outputs could not run during
  the outage, so the count starts no earlier than the recovery.
- **Stale**: the count is longer than the staleness duration.

The Outputs tab (``overview``) and the periodic check of the wake service
use this one rule. Only the periodic check uses the recovery floor.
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


def last_write_at(conn: sqlite3.Connection, row: OutputRow) -> str | None:
    """The time of the last write of ``row``, or ``None``: the newest write,
    and a shadow write from before TASK-150. A value from before the write
    history counts by its output row."""
    live = history.latest(conn, row.agent_id, row.key, shadow=False)
    would = history.latest(conn, row.agent_id, row.key, shadow=True)
    return latest(
        None if live is None else live.written_at,
        None if live is not None else row.last_confirmed or row.value_at,
        None if would is None else would.written_at,
    )


def latest(*times: str | None) -> str | None:
    """The latest of the times, or ``None`` with none."""
    found = [(_parse(t), t) for t in times if t is not None]
    return max(found)[1] if found else None


def _parse(at: str) -> datetime:
    when = datetime.fromisoformat(at)
    return when if when.tzinfo is not None else when.replace(tzinfo=UTC)


def is_stale(at: str, seconds: int, now: datetime) -> bool:
    """True if the write at ``at`` is older than ``seconds`` at ``now``. A
    time with no zone counts as UTC."""
    return (now - _parse(at)).total_seconds() > seconds


def stale_outputs(
    conn: sqlite3.Connection,
    agent_id: str,
    required: Mapping[str, int],
    *,
    now: datetime,
    floor: str | None = None,
) -> list[StaleOutput]:
    """The required outputs of the agent that are stale, by key. ``since``
    is the start of the count, no earlier than ``floor`` (the HA recovery,
    TASK-136). An output that ``agent.toml`` declares and the app did not
    create yet does not count."""
    found: list[StaleOutput] = []
    if not required:
        return found
    for row in list_for(conn, agent_id):
        seconds = required.get(row.key)
        if seconds is None:
            continue
        since = latest(
            last_write_at(conn, row),
            row.created_at,
            floor,
        )
        if since is not None and is_stale(since, seconds, now):
            found.append(StaleOutput(row.key, since, seconds))
    return sorted(found, key=lambda s: s.key)
