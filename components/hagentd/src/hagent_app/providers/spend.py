"""The spend that a provider reports next to the spend that the app recorded
(TASK-293.12).

The meter computes the cost of a call from its answer. The **provider spend** is the
amount that the account at the provider used. No machine can change it, so it checks the
meter. Only OpenRouter has an endpoint for it: ``total_usage`` of ``GET /credits``, the
sum of all time. ``CreditWatcher`` reads it each 15 minutes and at the start of each
budget day. ``openai`` and ``anthropic`` are **not compared**.

Each read ends an **interval**, the time since the read before it. ``SpendLedger`` adds
two numbers of the same interval to one budget day: the change of ``total_usage``, and
the cost of the calls that the meter recorded in it. The recorded calls count by their
row ID, so each one counts one time. ``provider_calls.budget_day`` has no part in it:
it is the day of the reservation, and a call can end on the next day.

- One read alone is no interval: the day then has no numbers to compare.
- A read in the first ``BOUNDARY`` minutes of a day ends the day before: its interval
  counts there.
- When that read is missing (the app was off, or OpenRouter did not answer), the whole
  interval counts for the new day. The cost view shows the times.
- A first read, another key or a lower ``total_usage`` starts new totals on both sides.
  The interval before it counts on no side. The row has a hash of the key, only to see
  that it is another one.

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
    """The two numbers of one budget day, in pico-USD, for the same time."""

    day: str
    provider_pusd: int
    recorded_pusd: int
    since: str
    until: str

    def differs(self, threshold_usd: float) -> bool:
        over = self.provider_pusd - self.recorded_pusd
        return threshold_usd > 0 and over > to_pusd(threshold_usd)


def _days_before(day: str, count: int) -> str:
    return (date.fromisoformat(day) - timedelta(days=count)).isoformat()


def _add_read(
    conn: sqlite3.Connection, now: datetime, total_pusd: int, account: str
) -> None:
    """Add the interval since the last read to its day (module docstring)."""
    today, read_at = now.date().isoformat(), now.isoformat()
    last = conn.execute(
        "SELECT * FROM provider_spend WHERE provider = ?"
        " ORDER BY budget_day DESC LIMIT 1",
        (COMPARED,),
    ).fetchone()
    # No call leaves this table, so a new call has a higher ID.
    [last_id] = conn.execute(
        "SELECT COALESCE(MAX(id), 0) FROM provider_calls"
    ).fetchone()
    state = (total_pusd, last_id, account, read_at)
    if (
        last is None
        or last["account"] != account
        or last["total_usage_pusd"] > total_pusd
    ):
        _put(conn, (today, None, None, *state, read_at))
    else:
        [recorded] = conn.execute(
            "SELECT COALESCE(SUM(cost_pusd), 0) FROM provider_calls"
            " WHERE provider = ? AND id > ? AND id <= ?",
            (COMPARED, last["last_call_id"], last_id),
        ).fetchone()
        change = (total_pusd - last["total_usage_pusd"], recorded)
        start = datetime.combine(now.date(), datetime.min.time(), now.tzinfo)
        yesterday = _days_before(today, 1)
        if last["budget_day"] == yesterday and now - start <= BOUNDARY:
            _put(conn, (yesterday, *change, *state, last["read_at"]))
            _put(conn, (today, None, None, *state, read_at))
        else:
            _put(conn, (today, *change, *state, last["read_at"]))
    conn.execute(
        "DELETE FROM provider_spend WHERE provider = ? AND budget_day < ?",
        (COMPARED, _days_before(today, KEEP_DAYS)),
    )


def _put(conn: sqlite3.Connection, row: tuple[Any, ...]) -> None:
    # A row keeps the start of its first interval, and its numbers when a new total
    # starts.
    conn.execute(
        "INSERT INTO provider_spend (provider, budget_day, spent_pusd, recorded_pusd,"
        " total_usage_pusd, last_call_id, account, read_at, since)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (provider, budget_day) DO UPDATE SET"
        " since = CASE WHEN spent_pusd IS NULL THEN excluded.since ELSE since END,"
        " spent_pusd = COALESCE(spent_pusd + excluded.spent_pusd, spent_pusd,"
        " excluded.spent_pusd),"
        " recorded_pusd = COALESCE(recorded_pusd + excluded.recorded_pusd,"
        " recorded_pusd, excluded.recorded_pusd),"
        " total_usage_pusd = excluded.total_usage_pusd,"
        " last_call_id = excluded.last_call_id,"
        " account = excluded.account, read_at = excluded.read_at",
        (COMPARED, *row),
    )


def _spends(conn: sqlite3.Connection, first_day: str) -> list[DaySpend]:
    """The days with an interval, the oldest first."""
    rows = conn.execute(
        "SELECT budget_day, spent_pusd, recorded_pusd, since, read_at"
        " FROM provider_spend WHERE provider = ? AND budget_day >= ?"
        " AND spent_pusd IS NOT NULL ORDER BY budget_day",
        (COMPARED, first_day),
    ).fetchall()
    return [DaySpend(*row) for row in rows]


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
        # Yesterday and today at the last read, the oldest first.
        self._found: list[DaySpend] = []
        # What the repair issue shows. ``None``: nothing to compare yet.
        self._shown: tuple[Any, ...] = (None,)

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
        """Compare today and yesterday with the setting again."""
        state, limit = self.status(), self._threshold()
        shown: tuple[Any, ...] = (state["differs"],)
        if state["differs"]:
            # The issue has the amounts to the cent.
            amounts = (state["provider_usd"], state["recorded_usd"])
            shown = (state["day"], *(round(a, 2) for a in amounts), limit)
        if shown != self._shown:
            self._shown = shown
            if self.on_change is not None:
                self.on_change()

    def status(self) -> dict[str, Any]:
        """The state for the link: the newest day that differs. ``differs`` is ``None``
        while there is nothing to compare."""
        limit = self._threshold()
        over = next((d for d in reversed(self._found) if d.differs(limit)), None)
        known = bool(self._found) or limit <= 0
        return {
            "differs": over is not None if known else None,
            "day": None if over is None else over.day,
            "provider_usd": None if over is None else _usd(over.provider_pusd),
            "recorded_usd": None if over is None else _usd(over.recorded_pusd),
            "threshold_usd": limit,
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
            # A day with one read and no call.
            sums += conn.execute(
                "SELECT provider, budget_day, 0 FROM provider_spend"
                " WHERE budget_day >= ? AND (provider, budget_day) NOT IN"
                " (SELECT provider, budget_day FROM provider_calls"
                " WHERE budget_day >= ?)",
                (first, first),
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
                "until": None,
                "differs": False,
            }
        for spend in found:
            rows.setdefault(COMPARED, {})[spend.day] = {
                "day": spend.day,
                "provider_usd": _usd(spend.provider_pusd),
                "recorded_usd": _usd(spend.recorded_pusd),
                "since": spend.since,
                "until": spend.until,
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
