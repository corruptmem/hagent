"""Read the large HA answers in pages (TASK-188).

HA sends the answer of one command as one WebSocket frame. A history, a
statistics or a logbook read over a long period can give a frame of tens or
hundreds of MB. The parse of such a frame stopped the event loop for 2.89 s on
the live install. HA has no paged form of these commands: ``history/stream``
and ``logbook/event_stream`` also send the past period in one message (the
logbook in at most two). So the functions here send the same command for short
time windows, one after the other, and join the answers.

Terms:

- **Page**: one command for one time window and one group of entities.
- **Page size**: the characters of the result frame of a page.

Rules:

- **Window size.** The first window is ``FIRST_WINDOW`` long. After each page
  the next window gets the length that gives about ``TARGET`` characters at
  the measured rate, at most ``MAX_GROWTH`` times longer and at least
  ``MIN_WINDOW``.
- **Limit.** When the pages of one read pass the limit of the caller, the
  read stops with ``HAResultTooLargeError``. The error names a shorter
  period or fewer entities. ``MAX_TOTAL`` (64 MiB) is the limit for a read
  into a workspace file: the answer then holds some hundred MB of Python
  objects. ``INLINE_TOTAL`` (4 MiB) is the limit for an answer that goes
  back in the tool result or in the HTTP answer to a machine. A larger
  answer is of no use there: the channel of a code agent carries at most
  4 MiB, and the JSON dump of the answer holds the event loop (124 ms for
  4 MiB of history).
- **Same result.** The joined answer is equal to the answer of one command.
  HA selects the history and the logbook rows with ``start < time < end``.
  So each page after the first starts ``EDGE`` (1 microsecond) before the end
  of the page before it: a row exactly at the edge is in the later page only.
  The statistics use ``start <= time < end`` and need no overlap.
- **History.** Only the first page has the state at the start time. Each later
  page has ``include_start_time_state`` off. With ``minimal_response``, HA
  gives the first row of each entity in full form, and later rows only when
  the state changes. The join applies the same rule at each page edge
  (``_join_history``).
- **Statistics.** A ``5minute`` or ``hour`` row is one stored row, so the
  windows can end at any time. HA builds ``day``, ``week``, ``month`` and
  ``year`` rows from local periods. Those reads stay one window and go in
  groups of statistic IDs instead.
- **Logbook.** HA fills the context fields of a row (``context_entity_id``
  and the like) from the rows of the same command. A row just after a page
  edge can lose these fields when its context row is in the page before.
- **Time zone.** A time with no offset is local time in HA. The functions read
  the time zone of HA (``get_config``) for it, as HA does. A time that does
  not parse goes to HA as one command, as before.

Measured on the development host: a page of ``TARGET`` characters parses in
about 5 ms. A larger page goes to the parse in pieces (``frames``).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from hagent_app.ha.client import HAError, HAResultTooLargeError

if TYPE_CHECKING:
    from hagent_app.ha.client import HAClient

_LOG = logging.getLogger(__name__)

# The page size that the window size aims at, in characters.
TARGET = 512 * 1024
# The most characters of all pages of one read into a file.
MAX_TOTAL = 64 * 1024 * 1024
# The most characters of all pages of an answer that goes back inline.
INLINE_TOTAL = 4 * 1024 * 1024
FIRST_WINDOW = timedelta(hours=1)
MIN_WINDOW = timedelta(minutes=1)
MAX_GROWTH = 8.0
# The most entities in one history page. A machine can read the history of
# each entity in its scope.
HISTORY_GROUP = 50
# The characters of one statistics row with all types, an upper estimate.
STATISTICS_ROW = 200
# The overlap of two history or logbook pages.
EDGE = timedelta(microseconds=1)
# HA keeps every row of these domains in full form, also with
# minimal_response (recorder/history/const.py, NEED_ATTRIBUTE_DOMAINS).
NEED_ATTRIBUTE_DOMAINS = frozenset(
    {"climate", "humidifier", "input_datetime", "thermostat", "water_heater"}
)
_SHORT_PERIODS = {"5minute": timedelta(minutes=5), "hour": timedelta(hours=1)}
_LONG_PERIODS = {
    "day": timedelta(days=1),
    "week": timedelta(days=7),
    "month": timedelta(days=28),
    "year": timedelta(days=365),
}

# Fetch one page: (start, end or None, first page) -> page size.
type _Fetch = Callable[[str, str | None, bool], Awaitable[int]]


class _Budget:
    """The characters of all pages of one read."""

    def __init__(self, what: str, limit: int | None, hint: str) -> None:
        self.what = what
        self.limit = MAX_TOTAL if limit is None else limit
        self.hint = hint
        self.total = 0
        self.pages = 0

    def add(self, size: int, reached: str | None = None) -> None:
        self.total += size
        self.pages += 1
        if self.total <= self.limit:
            return
        where = f" (up to {reached})" if reached else ""
        msg = (
            f"the {self.what} answer of HA is larger than"
            f" {self.limit / (1024 * 1024):g} MiB after {self.pages} pages{where};"
            f" {self.hint or 'ask for a shorter period or for fewer entities'}"
        )
        raise HAResultTooLargeError(msg)


async def history(
    ha: HAClient,
    command: Mapping[str, Any],
    *,
    limit: int | None = None,
    hint: str = "",
) -> Any:
    """The answer of ``history/history_during_period``, read in pages.
    ``limit`` is the most characters of all pages (default ``MAX_TOTAL``).
    ``hint`` replaces the advice of the error above the limit."""
    budget = _Budget("history", limit, hint)
    ids = command.get("entity_ids")
    times = await _times(ha, command)
    if times is None or not isinstance(ids, list) or not ids:
        return await _single(ha, command, budget)
    start, end = times
    minimal = bool(command.get("minimal_response"))
    joined: dict[str, list[Any]] = {}
    width = FIRST_WINDOW
    for group in _chunks(ids, HISTORY_GROUP):

        async def fetch(
            page_start: str, page_end: str | None, first: bool, group: list[Any] = group
        ) -> int:
            message = _window(command, page_start, page_end)
            message["entity_ids"] = group
            if not first:
                message["include_start_time_state"] = False
            result, size = await ha.command_sized(message)
            if isinstance(result, Mapping):
                _join_history(joined, result, minimal=minimal)
            return size

        width = await _walk(fetch, start, end, width=width, edge=EDGE, budget=budget)
    return _ordered(joined, ids)


async def statistics(
    ha: HAClient,
    command: Mapping[str, Any],
    *,
    limit: int | None = None,
    hint: str = "",
) -> Any:
    """The answer of ``recorder/statistics_during_period``, read in pages.
    ``limit`` and ``hint`` as for ``history``."""
    budget = _Budget("statistics", limit, hint)
    ids = command.get("statistic_ids")
    times = await _times(ha, command)
    if times is None or not isinstance(ids, list) or not ids:
        return await _single(ha, command, budget)
    start, end = times
    period = command.get("period", "hour")
    joined: dict[str, list[Any]] = {}
    step = _SHORT_PERIODS.get(str(period))
    if step is not None:
        rows = max(1, TARGET // (len(ids) * STATISTICS_ROW))

        async def fetch(page_start: str, page_end: str | None, _first: bool) -> int:
            message = _window(command, page_start, page_end)
            result, size = await ha.command_sized(message)
            if isinstance(result, Mapping):
                _join_lists(joined, result)
            return size

        await _walk(
            fetch, start, end, width=step * rows, edge=timedelta(0), budget=budget
        )
        return _ordered(joined, ids)
    # A long period: one window, groups of IDs.
    length = _LONG_PERIODS.get(str(period), timedelta(days=1))
    stop = end if end is not None else datetime.now(UTC)
    rows_each = max(1, (stop - start) // length + 2)
    for group in _chunks(ids, max(1, TARGET // (rows_each * STATISTICS_ROW))):
        result, size = await ha.command_sized({**command, "statistic_ids": group})
        budget.add(size)
        if isinstance(result, Mapping):
            _join_lists(joined, result)
    return _ordered(joined, ids)


async def logbook(
    ha: HAClient,
    command: Mapping[str, Any],
    *,
    limit: int | None = None,
    hint: str = "",
) -> Any:
    """The answer of ``logbook/get_events``, read in pages. ``limit`` and
    ``hint`` as for ``history``."""
    budget = _Budget("logbook", limit, hint)
    times = await _times(ha, command)
    if times is None:
        return await _single(ha, command, budget)
    start, end = times
    rows: list[Any] = []

    async def fetch(page_start: str, page_end: str | None, _first: bool) -> int:
        result, size = await ha.command_sized(_window(command, page_start, page_end))
        if isinstance(result, list):
            rows.extend(result)
        return size

    await _walk(fetch, start, end, width=FIRST_WINDOW, edge=EDGE, budget=budget)
    return rows


async def _single(ha: HAClient, command: Mapping[str, Any], budget: _Budget) -> Any:
    """One command, for a request that the functions cannot page."""
    result, size = await ha.command_sized(command)
    budget.add(size)
    return result


async def _walk(  # noqa: PLR0913 - keyword options of one walk
    fetch: _Fetch,
    start: datetime,
    end: datetime | None,
    *,
    width: timedelta,
    edge: timedelta,
    budget: _Budget,
) -> timedelta:
    """Fetch the windows from ``start`` to ``end`` (or now). Return the
    last window size, a good first size for the next group."""
    stop = end if end is not None else datetime.now(UTC)
    current = start
    first = True
    while True:
        after = current + width
        last = after >= stop
        page_start = current if first else current - edge
        page_end = (_iso(end) if end is not None else None) if last else _iso(after)
        size = await fetch(_iso(page_start), page_end, first)
        budget.add(size, page_end)
        if last:
            return width
        width = _next_width(width, size)
        current, first = after, False


def _next_width(width: timedelta, size: int) -> timedelta:
    growth = MAX_GROWTH if size <= 0 else min(MAX_GROWTH, TARGET / size)
    return max(MIN_WINDOW, width * growth)


def _window(command: Mapping[str, Any], start: str, end: str | None) -> dict[str, Any]:
    message = {**command, "start_time": start}
    if end is None:
        message.pop("end_time", None)
    else:
        message["end_time"] = end
    return message


def _join_history(
    joined: dict[str, list[Any]], page: Mapping[str, Any], *, minimal: bool
) -> None:
    """Add a page to the joined history, with the rule of ``minimal_response``
    at the page edge: HA gives a later row only when the state changes, with
    only the state and the time."""
    for entity_id, rows in page.items():
        if not isinstance(rows, list) or not rows:
            continue
        done = joined.get(str(entity_id))
        if done is None:
            joined[str(entity_id)] = list(rows)
            continue
        head = rows[0]
        domain = str(entity_id).split(".", 1)[0]
        if not minimal or domain in NEED_ATTRIBUTE_DOMAINS or not _row(head):
            done.extend(rows)
            continue
        before = done[-1].get("s") if _row(done[-1]) else None
        if head.get("s") != before:
            done.append({k: head[k] for k in ("s", "lu") if k in head})
        done.extend(rows[1:])


def _row(value: Any) -> bool:
    return isinstance(value, Mapping)


def _join_lists(joined: dict[str, list[Any]], page: Mapping[str, Any]) -> None:
    for key, rows in page.items():
        if isinstance(rows, list) and rows:
            joined.setdefault(str(key), []).extend(rows)


def _ordered(joined: dict[str, list[Any]], ids: Sequence[Any]) -> dict[str, Any]:
    """The joined answer in the order of the request, as HA gives it. A key
    that the request did not name comes last."""
    out = {str(i): joined[str(i)] for i in ids if str(i) in joined}
    out.update((k, v) for k, v in joined.items() if k not in out)
    return out


def _chunks(items: list[Any], size: int) -> Iterator[list[Any]]:
    for index in range(0, len(items), size):
        yield items[index : index + size]


async def _times(
    ha: HAClient, command: Mapping[str, Any]
) -> tuple[datetime, datetime | None] | None:
    """The start and the end of the command as UTC times, or ``None`` when a
    time does not parse."""
    raw_start = command.get("start_time")
    raw_end = command.get("end_time")
    start = _parse(raw_start)
    end = _parse(raw_end) if raw_end is not None else None
    if start is None or (raw_end is not None and end is None):
        return None
    zone: tzinfo | None = None
    if start.tzinfo is None or (end is not None and end.tzinfo is None):
        zone = await _time_zone(ha)
        if zone is None:
            return None
    return _utc(start, zone), _utc(end, zone) if end is not None else None


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _utc(value: datetime, zone: tzinfo | None) -> datetime:
    if value.tzinfo is None and zone is not None:
        value = value.replace(tzinfo=zone)
    return value.astimezone(UTC)


async def _time_zone(ha: HAClient) -> tzinfo | None:
    """The time zone of HA, for a time with no offset."""
    try:
        config = await ha.command({"type": "get_config"})
        name = config.get("time_zone") if isinstance(config, Mapping) else None
        return ZoneInfo(name) if isinstance(name, str) else None
    except (HAError, TimeoutError, ZoneInfoNotFoundError, ValueError) as err:
        _LOG.info("no HA time zone for a paged read: %s", err)
        return None


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="microseconds")
