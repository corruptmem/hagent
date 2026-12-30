"""The spend that a provider reports next to the spend that the app recorded
(TASK-293.12).

The meter computes the cost of a call from its answer. The **provider spend** is the
amount that the account at the provider used. No machine can change it, so it checks the
meter. Only OpenRouter has an endpoint for it: ``total_usage`` of ``GET /credits``, the
sum of all time. ``CreditWatcher`` reads it each 15 minutes and at the start of each
budget day. ``openai`` and ``anthropic`` are **not compared**.

``SpendLedger`` keeps one row for each budget day: the last ``total_usage`` and the
change of the day. Each read adds the change since the read before it:

- A read in the first ``BOUNDARY`` minutes of a day ends the day before: the change
  counts there. The next change counts for the new day.
- When that read is missing (the app was off, or OpenRouter did not answer), nobody
  knows how the change splits at midnight. All of it counts for the new day, and
  ``since`` has the time of the read before. The recorded spend of that day then also
  has the calls that ended after that time.
- A first read, another key or a lower ``total_usage`` starts a new count: the change is
  0. The row has a hash of the key, only to see that it is another one.

The two numbers **differ** when the provider spend of today or of yesterday is above the
recorded spend by more than the setting ``spend_difference_usd``. 0 turns the check off.
A lower provider spend is no fault: OpenRouter adds a call some time after its end. The
account can also have other users: their spend is in the provider spend, and this check
shows it.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from hagent_app.providers.config import PROVIDERS
from hagent_app.providers.meter import Clock, local_now
from hagent_app.providers.prices import from_pusd, to_pusd
from hagent_app.storage import Database
from hagent_app.storage.database import transaction

_LOG = logging.getLogger(__name__)

# HA shows the repair issue when the provider spend of a day is this amount in USD above
# the recorded spend (setting ``spend_difference_usd``). 0 turns the check off.
DEFAULT_SPEND_DIFFERENCE_USD = 1.0
# The only provider with an endpoint for its spend.
COMPARED = "openrouter"
BOUNDARY = timedelta(minutes=5)
# The rows that stay. The cost report has at most the same count of days.
KEEP_DAYS = 366


@dataclass(frozen=True, slots=True)
class DaySpend:
    """The two numbers of one budget day, in pico-USD."""

    day: str
    provider_pusd: int
    recorded_pusd: int
    # Not the start of the day: the time from which the change counts.
    since: str | None

    def differs(self, threshold_usd: float) -> bool:
        over = self.provider_pusd - self.recorded_pusd
        return threshold_usd > 0 and over > to_pusd(threshold_usd)


def _days_before(day: str, count: int) -> str:
    return (date.fromisoformat(day) - timedelta(days=count)).isoformat()


def _add_read(
    conn: sqlite3.Connection, now: datetime, total_pusd: int, account: str
) -> None:
    """Add the change since the last read to its day (module docstring)."""
    today, read_at = now.date().isoformat(), now.isoformat()
    last = conn.execute(
        "SELECT * FROM provider_spend WHERE provider = ?"
        " ORDER BY budget_day DESC LIMIT 1",
        (COMPARED,),
    ).fetchone()
    known = (
        last is not None
        and last["account"] == account
        and last["total_usage_pusd"] <= total_pusd
    )
    change = total_pusd - last["total_usage_pusd"] if known else 0
    since: str | None = last["read_at"] if known else read_at
    start = datetime.combine(now.date(), datetime.min.time(), now.tzinfo)
    yesterday = _days_before(today, 1)
    if known and last["budget_day"] == yesterday and now - start <= BOUNDARY:
        _put(conn, (yesterday, change, total_pusd, account, read_at, None))
        change, since = 0, None
    _put(conn, (today, change, total_pusd, account, read_at, since))
    conn.execute(
        "DELETE FROM provider_spend WHERE provider = ? AND budget_day < ?",
        (COMPARED, _days_before(today, KEEP_DAYS)),
    )


def _put(conn: sqlite3.Connection, row: tuple[Any, ...]) -> None:
    # A row keeps its first ``since``.
    conn.execute(
        "INSERT INTO provider_spend (provider, budget_day, spent_pusd,"
        " total_usage_pusd, account, read_at, since) VALUES (?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (provider, budget_day) DO UPDATE SET"
        " spent_pusd = spent_pusd + excluded.spent_pusd,"
        " total_usage_pusd = excluded.total_usage_pusd,"
        " account = excluded.account, read_at = excluded.read_at",
        (COMPARED, *row),
    )


def _recorded(conn: sqlite3.Connection, day: str, since: str | None) -> int:
    """The recorded spend of ``day``. With a ``since`` on an earlier day, also the calls
    of the days before that ended after it."""
    first = day if since is None else min(day, since[:10])
    row = conn.execute(
        "SELECT COALESCE(SUM(cost_pusd), 0) FROM provider_calls"
        " WHERE provider = ? AND budget_day BETWEEN ? AND ?"
        " AND (budget_day = ? OR julianday(finished_at) > julianday(?))",
        (COMPARED, first, day, day, since),
    ).fetchone()
    return int(row[0])


def _spends(conn: sqlite3.Connection, first_day: str) -> list[DaySpend]:
    """The days with a read, the oldest first."""
    rows = conn.execute(
        "SELECT budget_day, spent_pusd, since FROM provider_spend"
        " WHERE provider = ? AND budget_day >= ? ORDER BY budget_day",
        (COMPARED, first_day),
    ).fetchall()
    return [
        DaySpend(day, spent, _recorded(conn, day, since), since)
        for day, spent, since in rows
    ]


def _usd(pusd: int) -> float:
    return round(float(from_pusd(pusd)), 6)


class SpendLedger:
    """Stores the reads of the provider spend and compares them with the meter."""

    def __init__(
        self,
        database: Database,
        threshold: Callable[[], float],
        *,
        clock: Clock = local_now,
    ) -> None:
        self._db = database
        self._threshold = threshold
        self._clock = clock
        # Runs when the values of the repair issue change.
        self.on_change: Callable[[], None] | None = None
        # Yesterday and today at the last read. ``None``: no read since the start.
        self._found: list[DaySpend] | None = None
        # The newest of these days that differs.
        self._over: DaySpend | None = None
        self._shown: tuple[Any, ...] | None = None

    async def add(self, total_usage_usd: float, key: str) -> None:
        """Store one read of ``total_usage`` and compare again."""
        account = hashlib.sha256(key.encode()).hexdigest()[:16]
        now, total = self._clock(), to_pusd(total_usage_usd)

        def run(conn: sqlite3.Connection) -> list[DaySpend]:
            with transaction(conn):
                _add_read(conn, now, total, account)

                return _spends(conn, _days_before(now.date().isoformat(), 1))

        self._found = await self._db.run(run)
        self.recheck()

    def recheck(self) -> None:
        """Compare today and yesterday with the setting again. Before the first read
        after a start, the result stays unknown."""
        if self._found is None:
            return
        limit = self._threshold()
        newest = reversed(self._found)
        self._over = next((d for d in newest if d.differs(limit)), None)
        shown = self._values()
        if shown != self._shown:
            self._shown = shown
            if self.on_change is not None:
                self.on_change()

    def _values(self) -> tuple[Any, ...]:
        """What the repair issue shows, to the cent."""
        if self._over is None:
            return (False,)
        amounts = (self._over.provider_pusd, self._over.recorded_pusd)
        return (
            self._over.day,
            *(round(_usd(a), 2) for a in amounts),
            self._threshold(),
        )

    def status(self) -> dict[str, Any]:
        """The state for the link. ``differs`` is ``None`` before the first read."""
        over = self._over
        return {
            "differs": None if self._found is None else over is not None,
            "day": None if over is None else over.day,
            "provider_usd": None if over is None else _usd(over.provider_pusd),
            "recorded_usd": None if over is None else _usd(over.recorded_pusd),
            "threshold_usd": self._threshold(),
        }

    async def report(self, days: int) -> dict[str, Any]:
        """Both numbers of each of the last ``days`` budget days, for each provider with
        a spend in this time."""
        today = self._clock().date().isoformat()
        first = _days_before(today, days - 1)

        def run(conn: sqlite3.Connection) -> tuple[list[DaySpend], Sequence[Any]]:
            sums = conn.execute(
                "SELECT provider, budget_day, SUM(cost_pusd) FROM provider_calls"
                " WHERE budget_day >= ? GROUP BY provider, budget_day",
                (first,),
            ).fetchall()
            return _spends(conn, first), sums

        found, sums = await self._db.run(run)
        limit = self._threshold()
        rows: dict[str, dict[str, dict[str, Any]]] = {}
        for provider, day, cost in sums:
            rows.setdefault(provider, {})[day] = {
                "day": day,
                "provider_usd": None,
                "recorded_usd": _usd(cost),
                "since": None,
                "differs": False,
            }
        for spend in found:
            rows.setdefault(COMPARED, {})[spend.day] = {
                "day": spend.day,
                "provider_usd": _usd(spend.provider_pusd),
                "recorded_usd": _usd(spend.recorded_pusd),
                "since": spend.since,
                "differs": spend.differs(limit),
            }
        names = [
            *(p for p in PROVIDERS if p in rows),
            *sorted(rows.keys() - {*PROVIDERS}),
        ]
        return {
            "since": first,
            "threshold_usd": limit,
            "providers": [
                {
                    "provider": name,
                    "compared": name == COMPARED,
                    "days": [rows[name][day] for day in sorted(rows[name])],
                }
                for name in names
            ],
        }
