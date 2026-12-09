"""The measured use of each model (TASK-222, TASK-172 finding).

The meter writes one ``provider_calls`` row for each provider request
(``meter.py``). This module reads those rows and gives, for each model and
each purpose, the figures that help an agent choose a model:

- ``calls``: the count of meter rows in the window. It is always present.
- ``error_rate`` and ``errors``: the share of rows with status ``error``,
  and the count of each error class. A **refusal** is a row with
  ``cost_source = 'refused'`` (the provider refused the request before it
  read it). A **timeout** is an error whose text names a timeout. Each
  other error is **other**.
- ``ttft_p50_s`` and ``ttft_p90_s``: the time to first token (TTFT), the
  time from the send of a request to the first streamed event
  (``stream_stats.first_event_s``). Only streamed calls have it.
- ``decode_tps_p50``: the decode rate, output tokens per second after the
  first event. A call with fewer than 50 output tokens does not count.
- ``usd_per_call_mean`` and ``usd_per_call_p90``: the cost of one call. The
  rows with an estimated cost (``cost_source`` ``estimated`` or
  ``reserved``) do not count; ``estimated_calls`` counts them apart.
- ``first`` and ``last``: the dates of the first and the last call.

A **percentile** is the value below which a given share of the samples
falls; p50 is the median. Each metric is ``null`` when the purpose has
fewer than ``MIN_SAMPLES`` calls, or when the metric has fewer than
``MIN_SAMPLES`` samples.

Privacy: the figures are an aggregate over all agents of the installation.
The query reads no agent ID, so no agent sees the work rhythm of another.

``ModelUsage`` caches the figures of each window for ``CACHE_SECONDS``. The
query reads the index ``provider_calls_model_usage`` (model, purpose,
started_at): first the model and purpose pairs, then one index range for
each pair.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    import sqlite3

    from hagent_app.storage import Database

# A metric needs at least this many samples (and the purpose this many
# calls); else it is null.
MIN_SAMPLES = 20
# The cache time of the figures of one window.
CACHE_SECONDS = 600.0
# The windows of the tool argument ``usage``.
type UsageWindow = Literal["none", "7d", "30d"]
WINDOW_DAYS: dict[str, int] = {"7d": 7, "30d": 30}
DEFAULT_WINDOW: UsageWindow = "7d"
# The most purposes of one model in a listing without a purpose filter.
TOP_PURPOSES = 5
# A call with fewer output tokens does not count for the decode rate.
MIN_DECODE_TOKENS = 50
PICO = 10**12
# The cost sources that are estimates (TASK-169, TASK-175).
ESTIMATED_SOURCES = frozenset({"estimated", "reserved"})
# The instruction line where an agent chooses a model (TASK-172 finding):
# the llm.ask description and the delegate_task guidance.
MODEL_CHOICE_LINE = (
    "To choose a model, call llm.list_models: it gives the operator tier, "
    "prices and the measured cost, speed and errors of each model for each "
    "job. Compare models only for the same job. Use the lightest tier that "
    "can do the task."
)
_TIMEOUT = re.compile(r"timeout|timed out", re.IGNORECASE)

PAIRS_SQL = (
    "SELECT DISTINCT model, purpose FROM provider_calls WHERE purpose IS NOT NULL"
)
ROWS_SQL = (
    "SELECT provider, started_at, status, error, cost_source, cost_pusd,"
    " output_tokens, stream_stats FROM provider_calls"
    " WHERE model = ? AND purpose = ? AND started_at >= ?"
)


@dataclass(slots=True)
class _Group:
    """The rows of one provider, model and purpose."""

    calls: int = 0
    refusals: int = 0
    timeouts: int = 0
    other_errors: int = 0
    estimated: int = 0
    costs: list[float] = field(default_factory=list[float])
    ttft: list[float] = field(default_factory=list[float])
    decode: list[float] = field(default_factory=list[float])
    first: str = ""
    last: str = ""

    def add(self, row: Sequence[Any]) -> None:
        _provider, started_at, status, error, source, cost, output, stream = row
        self.calls += 1
        day = str(started_at)[:10]
        self.first = day if not self.first else min(self.first, day)
        self.last = max(self.last, day)
        if status == "error":
            if source == "refused":
                self.refusals += 1
            elif _TIMEOUT.search(error or ""):
                self.timeouts += 1
            else:
                self.other_errors += 1
        if source in ESTIMATED_SOURCES:
            self.estimated += 1
        elif cost is not None:
            self.costs.append(int(cost) / PICO)
        first, last = _stream_times(stream)
        if first is not None:
            self.ttft.append(first)
            if (
                last is not None
                and last > first
                and int(output or 0) >= MIN_DECODE_TOKENS
            ):
                self.decode.append(int(output) / (last - first))

    def data(self, purpose: str) -> dict[str, Any]:
        enough = self.calls >= MIN_SAMPLES
        errors = self.refusals + self.timeouts + self.other_errors
        return {
            "purpose": purpose,
            "calls": self.calls,
            "error_rate": round(errors / self.calls, 4) if enough else None,
            "errors": (
                {
                    "refusal": self.refusals,
                    "timeout": self.timeouts,
                    "other": self.other_errors,
                }
                if enough
                else None
            ),
            "ttft_p50_s": _rounded(_pct(self.ttft, 0.5, enough), 2),
            "ttft_p90_s": _rounded(_pct(self.ttft, 0.9, enough), 2),
            "decode_tps_p50": _rounded(_pct(self.decode, 0.5, enough), 1),
            "usd_per_call_mean": _rounded(_mean(self.costs, enough), 6),
            "usd_per_call_p90": _rounded(_pct(self.costs, 0.9, enough), 6),
            "estimated_calls": self.estimated,
            "first": self.first,
            "last": self.last,
        }


def _stream_times(raw: Any) -> tuple[float | None, float | None]:
    if not raw:
        return None, None
    try:
        stats = json.loads(raw)
    except ValueError:
        return None, None
    if not isinstance(stats, dict):
        return None, None
    return _seconds(stats.get("first_event_s")), _seconds(stats.get("last_event_s"))


def _seconds(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def _pct(values: list[float], share: float, enough: bool) -> float | None:
    """The nearest-rank percentile, or ``None`` for too few samples."""
    if not enough or len(values) < MIN_SAMPLES:
        return None
    ordered = sorted(values)
    index = max(math.ceil(share * len(ordered)) - 1, 0)
    return ordered[index]


def _mean(values: list[float], enough: bool) -> float | None:
    if not enough or len(values) < MIN_SAMPLES:
        return None
    return sum(values) / len(values)


def _rounded(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


@dataclass(frozen=True, slots=True)
class UsageSnapshot:
    """The figures of one window: by (provider, model), the figures of each
    purpose, the purpose with the most calls first."""

    window_days: int
    by_model: Mapping[tuple[str, str], Sequence[Mapping[str, Any]]]

    def block(
        self, provider: str, model: str, purpose: str | None = None
    ) -> dict[str, Any] | None:
        """The ``usage`` block of one model, or ``None`` when the window has
        no call of it (of ``purpose``, when given). Without ``purpose``, it
        holds the ``TOP_PURPOSES`` purposes with the most calls."""
        rows = self.by_model.get((provider, model), ())
        if purpose is not None:
            rows = [r for r in rows if r["purpose"] == purpose]
        if not rows:
            return None
        return {
            "window_days": self.window_days,
            "by_purpose": [dict(r) for r in rows[:TOP_PURPOSES]],
        }

    def purpose(
        self, provider: str, model: str, purpose: str
    ) -> Mapping[str, Any] | None:
        """The figures of one purpose of one model, or ``None``."""
        for row in self.by_model.get((provider, model), ()):
            if row["purpose"] == purpose:
                return row
        return None


def read_usage(conn: sqlite3.Connection, since: str, window_days: int) -> UsageSnapshot:
    """The figures of the meter rows that started at ``since`` or later
    (ISO text in the clock of the meter). It runs in the database thread."""
    pairs = conn.execute(PAIRS_SQL).fetchall()
    groups: dict[tuple[str, str, str], _Group] = {}
    for model, purpose in pairs:
        for row in conn.execute(ROWS_SQL, (model, purpose, since)):
            key = (str(row[0]), str(model), str(purpose))
            group = groups.get(key)
            if group is None:
                group = groups[key] = _Group()
            group.add(row)
    by_model: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for (provider, model, purpose), group in groups.items():
        by_model.setdefault((provider, model), []).append(group.data(purpose))
    for rows in by_model.values():
        rows.sort(key=lambda r: (-r["calls"], r["purpose"]))
    return UsageSnapshot(window_days, by_model)


class ModelUsage:
    """The figures of each window, cached for ``CACHE_SECONDS``. A lock
    keeps two reads of the same window apart."""

    def __init__(
        self,
        db: Database,
        clock: Callable[[], datetime],
        *,
        cache_seconds: float = CACHE_SECONDS,
    ) -> None:
        self._db = db
        self._clock = clock
        self._cache_seconds = cache_seconds
        self._cache: dict[int, tuple[datetime, UsageSnapshot]] = {}
        self._daily: dict[int, tuple[str, UsageSnapshot]] = {}
        self._lock = asyncio.Lock()

    async def daily(self, window: UsageWindow) -> UsageSnapshot | None:
        """The figures of ``window`` as of the first read of the day of the
        clock, or ``None`` for ``none``. The model menu of
        ``delegate_task`` uses them: the menu is part of the instructions
        of a turn, so a note that changed with each turn would end the
        prompt cache of each turn. These figures change once a day."""
        days = WINDOW_DAYS.get(window)
        if days is None:
            return None
        today = self._clock().date().isoformat()
        kept = self._daily.get(days)
        if kept is not None and kept[0] == today:
            return kept[1]
        found = await self.snapshot(window)
        if found is not None:
            self._daily[days] = (today, found)
        return found

    async def snapshot(self, window: UsageWindow) -> UsageSnapshot | None:
        """The figures of ``window``, or ``None`` for ``none``."""
        days = WINDOW_DAYS.get(window)
        if days is None:
            return None
        async with self._lock:
            now = self._clock()
            cached = self._cache.get(days)
            if cached is not None and (
                timedelta(0) <= now - cached[0] < timedelta(seconds=self._cache_seconds)
            ):
                return cached[1]
            since = (now - timedelta(days=days)).isoformat()
            found = await self._db.run(lambda conn: read_usage(conn, since, days))
            self._cache[days] = (now, found)
            return found
