"""The staleness rule of required outputs (TASK-126).

Terms:

- **Required output**: an output that the harness of its agent names in
  ``required_outputs``, with a staleness duration. Each other output is
  **optional**. The machine harness names no required output.
- **Staleness duration**: the most seconds between two writes of a
  required output.
- **Last write**: the newest write of the output. A confirmation (the
  same value sent again) counts.
- **Stale**: the time since the last write is longer than the staleness
  duration.
"""

from __future__ import annotations

from datetime import UTC, datetime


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
