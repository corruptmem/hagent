"""Standard 5-field cron expressions in a time zone (design section 12).

The rules are the rules of the app scheduler (``hagent_app.scheduler.cron``
on APScheduler 3):

- The fields are minute, hour, day of the month, month and day of the
  week. In the day-of-week field, 0 and 7 are Sunday.
- A field takes ``*``, a number, a range ``a-b``, a step ``*/n``, ``a-b/n``
  or ``a/n``, and lists of these. Month and day names (``jan``, ``mon``)
  are also valid.
- When both day fields are set, a time matches only when both match.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo

_MONTHS = (
    "jan", "feb", "mar", "apr", "may", "jun",
    "jul", "aug", "sep", "oct", "nov", "dec",
)  # fmt: skip
_DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
# The most days that ``next_after`` looks ahead: a leap day on a weekday
# can take years.
_HORIZON_DAYS = 366 * 8


class CronError(ValueError):
    """The expression is not a valid 5-field cron expression."""


def _value(text: str, names: tuple[str, ...], first: int) -> int:
    lowered = text.lower()
    if lowered in names:
        return names.index(lowered) + first
    if not text.isdigit():
        msg = f"not a cron value: {text!r}"
        raise CronError(msg)
    return int(text)


def _field(
    text: str, low: int, high: int, names: tuple[str, ...] = (), first: int = 0
) -> frozenset[int]:
    found: set[int] = set()
    for part in text.split(","):
        base, _, step_text = part.partition("/")
        step = 1
        if step_text:
            if not step_text.isdigit() or int(step_text) < 1:
                msg = f"not a valid cron step: {part!r}"
                raise CronError(msg)
            step = int(step_text)
        if base == "*":
            start, end = low, high
        elif "-" in base:
            left, right = base.split("-", 1)
            start, end = _value(left, names, first), _value(right, names, first)
        else:
            start = _value(base, names, first)
            # ``a/n`` runs to the last value. In the day-of-week field that
            # is 6 (Saturday), as in the app (``_expand_days``), not 7.
            end = min(high, 6) if step_text and names == _DAYS else high
            end = end if step_text else start
        if not (low <= start <= high and low <= end <= high and start <= end):
            msg = f"not a valid cron range: {part!r}"
            raise CronError(msg)
        found.update(range(start, end + 1, step))
    return frozenset(found)


@dataclass(frozen=True, slots=True)
class Cron:
    """A parsed expression."""

    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    any_day: bool
    any_weekday: bool

    @classmethod
    def parse(cls, expression: str) -> Cron:
        parts = expression.split()
        if len(parts) != 5:  # noqa: PLR2004
            msg = "a cron expression has 5 fields"
            raise CronError(msg)
        minute, hour, day, month, weekday = parts
        weekdays = frozenset(d % 7 for d in _field(weekday, 0, 7, _DAYS))
        return cls(
            minutes=_field(minute, 0, 59),
            hours=_field(hour, 0, 23),
            days=_field(day, 1, 31),
            months=_field(month, 1, 12, _MONTHS, 1),
            weekdays=weekdays,
            any_day=day == "*",
            any_weekday=weekday == "*",
        )

    def _day_matches(self, day: date) -> bool:
        if day.month not in self.months:
            return False
        # Python: Monday is 0. Cron: Sunday is 0.
        weekday = (day.weekday() + 1) % 7
        return (self.any_day or day.day in self.days) and (
            self.any_weekday or weekday in self.weekdays
        )

    def next_after(self, after: datetime, zone: tzinfo) -> datetime:
        """The first fire time after ``after`` (an aware time), as an aware
        time in ``zone``."""
        local = after.astimezone(zone)
        day = local.date()
        for _ in range(_HORIZON_DAYS):
            if self._day_matches(day):
                for hour in sorted(self.hours):
                    for minute in sorted(self.minutes):
                        fire = datetime(
                            day.year, day.month, day.day, hour, minute, tzinfo=zone
                        )
                        if fire > after:
                            return fire
            day += timedelta(days=1)
        msg = "the cron expression has no fire time"
        raise CronError(msg)
