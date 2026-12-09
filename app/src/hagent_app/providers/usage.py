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

A refusal does not count for the cost of a call: it did no work. The meter
writes the error "the provider did not report usage" for a call that
completed without a usage report. That row counts as an **other** error.

A **percentile** is the value below which a given share of the samples
falls; p50 is the median. Each metric is ``null`` when the purpose has
fewer than ``MIN_SAMPLES`` calls, or when the metric has fewer than
``MIN_SAMPLES`` samples. Only ``calls`` and ``estimated_calls`` are always
present: below ``MIN_SAMPLES`` calls, also ``first`` and ``last`` are
``null``, so that the dates of a few calls of one agent do not show.

Privacy: the figures are an aggregate over all agents of the installation.
The query reads no agent ID, so no agent sees the work rhythm of another.

The **goal outcomes** of a model (TASK-224, ``code/outcomes.py``) are the
verdicts of the goal verifier and the reviews of the trajectory judge in
the turns that ran on the model (``models.chat`` of the turn). The block
holds them in ``outcomes``, apart from ``by_purpose``: the rows of
``by_purpose`` are the calls of a model, and the goal outcomes rate the
model of the turn, not the model of the verifier or the judge.

- ``goal_verifier.verdicts``: the accepted and the rejected claims.
  ``failed`` counts apart the claims that the judge model did not judge.
  ``acceptance_rate``: the share of accepted claims among ``verdicts``.
- ``trajectory_judge.reviews``: the reviews; ``steers``: the reviews that
  steered the turn. A **judged turn** is a turn with one review or more.
  The judge reviews a turn after each 10 model requests, so a short turn
  is no judged turn. ``steers_per_turn``: ``steers`` divided by the
  judged turns.

The counts are always present. A rate is ``null`` below ``MIN_SAMPLES``
verdicts or judged turns. The read counts the judged turns by their
invocation IDs in memory, and gives only the count. ``purpose`` does not
filter ``outcomes``.

``ModelUsage`` caches the figures of each window for ``CACHE_SECONDS``.
``read_usage`` reads the index ``provider_calls_model_usage`` (model,
purpose, started_at) in short steps: one index seek for each model and
each purpose, then pages of at most ``PAGE_ROWS`` rows for each pair. No
step returns more than ``PAGE_ROWS`` meter rows (see ``read_usage``). It
reads ``code_goal_outcomes`` in the same way: one index seek for each
model, then pages of at most ``PAGE_ROWS`` rows of the index (model, at).
"""

from __future__ import annotations

import asyncio
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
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
    "To choose a model, call llm.list_models: operator tier, prices, and "
    "measured cost, speed and errors per job. Compare models for the same "
    "job only. Use the lightest tier that can do the task."
)
_TIMEOUT = re.compile(r"timeout|timed out", re.IGNORECASE)

# The longest single database step of a read: at most this many meter rows
# (S1 of the batch 8 review). Each page is its own ``Database.run``, so a
# meter write or a reservation waits for one page at most, not for the
# whole window.
PAGE_ROWS = 500
# The next model after ``?``: one index seek.
NEXT_MODEL_SQL = (
    "SELECT model FROM provider_calls WHERE model > ? ORDER BY model LIMIT 1"
)
# The next purpose of a model after ``?``: one index seek. ``> ''`` (no
# ``IS NOT NULL``) skips the rows with no purpose inside the seek.
NEXT_PURPOSE_SQL = (
    "SELECT purpose FROM provider_calls WHERE model = ? AND purpose > ?"
    " ORDER BY purpose LIMIT 1"
)


# One page of the rows of one model and purpose, in index order after the
# key (started_at, id). The first page starts at (since, -1). For each
# stream time: a number from stream_stats, else NULL. The nested
# CASE keeps json_type and json_extract off a malformed text (they raise on
# it) and gives NULL for a JSON true (json_extract makes it 1).
ROWS_SQL = (
    "SELECT id, provider, started_at, status, error, cost_source, cost_pusd,"
    " output_tokens,"
    " CASE WHEN json_valid(stream_stats) THEN"
    " CASE WHEN json_type(stream_stats, '$.first_event_s') IN ('integer', 'real')"
    " THEN json_extract(stream_stats, '$.first_event_s') END END,"
    " CASE WHEN json_valid(stream_stats) THEN"
    " CASE WHEN json_type(stream_stats, '$.last_event_s') IN ('integer', 'real')"
    " THEN json_extract(stream_stats, '$.last_event_s') END END"
    " FROM provider_calls"
    " WHERE model = ? AND purpose = ? AND (started_at, id) > (?, ?)"
    " ORDER BY started_at, id LIMIT ?"
)


# The next model of the goal outcomes after ``?``: one index seek.
NEXT_OUTCOME_MODEL_SQL = (
    "SELECT model FROM code_goal_outcomes WHERE model > ? ORDER BY model LIMIT 1"
)
# One page of the goal outcomes of one model, in index order after the key
# (at, id). No agent ID: the figures are an aggregate.
OUTCOME_ROWS_SQL = (
    "SELECT id, provider, invocation_id, kind, at FROM code_goal_outcomes"
    " WHERE model = ? AND (at, id) > (?, ?) ORDER BY at, id LIMIT ?"
)


@dataclass(slots=True)
class _Outcomes:
    """The goal outcomes of one provider and model."""

    accepted: int = 0
    rejected: int = 0
    failed: int = 0
    reviews: int = 0
    steers: int = 0
    judged: set[str] = field(default_factory=set[str])

    def add(self, invocation_id: str, kind: str) -> None:
        if kind == "accepted":
            self.accepted += 1
        elif kind == "rejected":
            self.rejected += 1
        elif kind == "failed":
            self.failed += 1
        elif kind in ("steer", "all_good"):
            self.reviews += 1
            self.steers += kind == "steer"
            self.judged.add(invocation_id)

    def data(self) -> dict[str, Any]:
        verdicts = self.accepted + self.rejected
        turns = len(self.judged)
        return {
            "goal_verifier": {
                "verdicts": verdicts,
                "failed": self.failed,
                "acceptance_rate": round(self.accepted / verdicts, 4)
                if verdicts >= MIN_SAMPLES
                else None,
            },
            "trajectory_judge": {
                "reviews": self.reviews,
                "judged_turns": turns,
                "steers": self.steers,
                "steers_per_turn": round(self.steers / turns, 4)
                if turns >= MIN_SAMPLES
                else None,
            },
        }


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
        (_id, _provider, started_at, status, error, source, cost, output) = row[:8]
        first, last = _seconds(row[8]), _seconds(row[9])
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
        elif source != "refused" and cost is not None:
            # A refusal did no work, so it does not lower the cost of a call.
            self.costs.append(int(cost) / PICO)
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
            "first": self.first if enough else None,
            "last": self.last if enough else None,
        }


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
    # The goal outcomes of each (provider, model) (TASK-224).
    outcomes: Mapping[tuple[str, str], Mapping[str, Any]] = field(
        default_factory=dict[tuple[str, str], Mapping[str, Any]]
    )

    def block(
        self, provider: str, model: str, purpose: str | None = None
    ) -> dict[str, Any] | None:
        """The ``usage`` block of one model, or ``None`` when the window has
        no call of it (of ``purpose``, when given). Without ``purpose``, it
        holds the ``TOP_PURPOSES`` purposes with the most calls.
        ``outcomes``: the goal outcomes of the turns on the model, or
        ``None`` when the window has none (TASK-224)."""
        rows = self.by_model.get((provider, model), ())
        if purpose is not None:
            rows = [r for r in rows if r["purpose"] == purpose]
        if not rows:
            return None
        outcomes = self.outcomes.get((provider, model))
        return {
            "window_days": self.window_days,
            "by_purpose": [dict(r) for r in rows[:TOP_PURPOSES]],
            "outcomes": None if outcomes is None else dict(outcomes),
        }

    def purpose(
        self, provider: str, model: str, purpose: str
    ) -> Mapping[str, Any] | None:
        """The figures of one purpose of one model, or ``None``."""
        for row in self.by_model.get((provider, model), ()):
            if row["purpose"] == purpose:
                return row
        return None


@dataclass(slots=True)
class _Reader:
    """One read of the figures, in short database steps. Each step is one
    ``Database.run``: one index seek for the next model or purpose, or one
    page of at most ``page_rows`` meter rows. Other database work runs
    between the steps."""

    since: str
    page_rows: int = PAGE_ROWS
    groups: dict[tuple[str, str, str], _Group] = field(
        default_factory=dict[tuple[str, str, str], _Group]
    )
    outcomes: dict[tuple[str, str], _Outcomes] = field(
        default_factory=dict[tuple[str, str], _Outcomes]
    )

    def next_model(self, conn: sqlite3.Connection, after: str) -> str | None:
        row = conn.execute(NEXT_MODEL_SQL, (after,)).fetchone()
        return None if row is None else str(row[0])

    def next_purpose(
        self, conn: sqlite3.Connection, model: str, after: str
    ) -> str | None:
        row = conn.execute(NEXT_PURPOSE_SQL, (model, after)).fetchone()
        return None if row is None else str(row[0])

    def page(
        self,
        conn: sqlite3.Connection,
        model: str,
        purpose: str,
        key: tuple[str, int],
    ) -> tuple[int, tuple[str, int]]:
        """Add one page of rows after ``key``; give the row count and the
        key of the last row."""
        rows = conn.execute(
            ROWS_SQL, (model, purpose, key[0], key[1], self.page_rows)
        ).fetchall()
        for row in rows:
            group_key = (str(row[1]), model, purpose)
            group = self.groups.get(group_key)
            if group is None:
                group = self.groups[group_key] = _Group()
            group.add(row)
        if rows:
            key = (str(rows[-1][2]), int(rows[-1][0]))
        return len(rows), key

    def next_outcome_model(self, conn: sqlite3.Connection, after: str) -> str | None:
        row = conn.execute(NEXT_OUTCOME_MODEL_SQL, (after,)).fetchone()
        return None if row is None else str(row[0])

    def outcome_page(
        self, conn: sqlite3.Connection, model: str, key: tuple[str, int]
    ) -> tuple[int, tuple[str, int]]:
        """Add one page of goal outcomes after ``key``; give the row count
        and the key of the last row."""
        rows = conn.execute(
            OUTCOME_ROWS_SQL, (model, key[0], key[1], self.page_rows)
        ).fetchall()
        for _id, provider, invocation_id, kind, _at in rows:
            group_key = (str(provider), model)
            group = self.outcomes.get(group_key)
            if group is None:
                group = self.outcomes[group_key] = _Outcomes()
            group.add(str(invocation_id), str(kind))
        if rows:
            key = (str(rows[-1][4]), int(rows[-1][0]))
        return len(rows), key


async def read_usage(
    db: Database, since: str, window_days: int, *, page_rows: int = PAGE_ROWS
) -> UsageSnapshot:
    """The figures of the meter rows that started at ``since`` or later
    (ISO text in the clock of the meter).

    The read never holds the database thread for the whole window. Each
    ``db.run`` is one index seek or one page of at most ``page_rows`` rows
    (S1 of the batch 8 review). The count of steps is the count of models,
    plus the count of (model, purpose) pairs, plus one page for each
    ``page_rows`` rows in the window and one last page for each pair.
    Each page returns at most ``page_rows`` rows. The index seek of a page
    is on ``started_at`` alone, so a page can also pass over the earlier
    rows with the ``started_at`` of the page key. The meter writes times
    in microseconds, so such rows are few.

    A row that the meter writes during the read, behind the page key, can
    be missing. The figures are an aggregate, so that is acceptable."""
    reader = _Reader(since, page_rows)
    model = await db.run(partial(reader.next_model, after=""))
    while model is not None:
        purpose = await db.run(partial(reader.next_purpose, model=model, after=""))
        while purpose is not None:
            key: tuple[str, int] = (since, -1)
            count = page_rows
            while count >= page_rows:
                count, key = await db.run(
                    partial(reader.page, model=model, purpose=purpose, key=key)
                )
            purpose = await db.run(
                partial(reader.next_purpose, model=model, after=purpose)
            )
        model = await db.run(partial(reader.next_model, after=model))
    await _read_outcomes(db, reader, since)
    by_model: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for (provider, model_name, purpose_name), group in reader.groups.items():
        by_model.setdefault((provider, model_name), []).append(group.data(purpose_name))
    for rows in by_model.values():
        rows.sort(key=lambda r: (-r["calls"], r["purpose"]))
    outcomes = {key: group.data() for key, group in reader.outcomes.items()}
    return UsageSnapshot(window_days, by_model, outcomes)


async def _read_outcomes(db: Database, reader: _Reader, since: str) -> None:
    """The goal outcomes since ``since`` (TASK-224), in the same short
    steps as the meter rows: one index seek for each model, then pages of at
    most ``page_rows`` rows."""
    model = await db.run(partial(reader.next_outcome_model, after=""))
    while model is not None:
        key: tuple[str, int] = (since, -1)
        count = reader.page_rows
        while count >= reader.page_rows:
            count, key = await db.run(
                partial(reader.outcome_page, model=model, key=key)
            )
        model = await db.run(partial(reader.next_outcome_model, after=model))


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
            found = await read_usage(self._db, since, days)
            self._cache[days] = (now, found)
            return found
