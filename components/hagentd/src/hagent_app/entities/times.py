"""Dates and times of managed outputs and inputs (TASK-272).

The app stores one canonical form of each value, so equal values compare equal:

- a date: ``YYYY-MM-DD``;
- a time of day: ``HH:MM:SS``;
- a **moment** (a date with a time): ISO 8601 in UTC with whole seconds, for
  example ``2026-01-31T07:30:00+00:00``. HA shows whole seconds too.

``date.fromisoformat`` and its relatives also take week dates and short forms.
The patterns here refuse them.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time

_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIME = re.compile(r"[0-9]{2}:[0-9]{2}:[0-9]{2}")
_MOMENT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-9]{2})"
)
DATE_FORM = "a date YYYY-MM-DD"
TIME_FORM = "a time HH:MM:SS"
MOMENT_FORM = "a time in ISO 8601 with an offset, for example 2026-01-31T07:30:00+00:00"


def parse_date(value: object) -> str | None:
    """The canonical form of a date, or ``None`` for a value that is none."""
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def parse_time(value: object) -> str | None:
    """The canonical form of a time of day, or ``None``."""
    if not isinstance(value, str) or not _TIME.fullmatch(value):
        return None
    try:
        parsed = time.fromisoformat(value)
    except ValueError:
        return None
    # ``24:00:00`` parses as midnight.
    return value if parsed.isoformat() == value else None


def parse_moment(value: object) -> str | None:
    """The canonical form (UTC, whole seconds) of a moment, or ``None``."""
    if not isinstance(value, str) or not _MOMENT.fullmatch(value):
        return None
    if value[11:13] == "24":
        return None
    try:
        moment = datetime.fromisoformat(value).astimezone(UTC)
    except ValueError, OverflowError:
        # The offset can move a time past the year 1 or 9999.
        return None
    return moment.replace(microsecond=0).isoformat()
