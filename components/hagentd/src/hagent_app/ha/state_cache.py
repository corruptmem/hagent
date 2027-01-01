"""The HA state cache (design section 13.2).

The cache keeps a current copy of every entity state. Tools and rule
templates read states from the cache, not from HA, so that all reads in one
invocation see the same data.

On each connect, the cache loads all states again:

1. The client subscribes to ``state_changed`` events first. The cache holds
   the events that arrive while it loads.
2. The cache calls ``get_states`` and builds a new copy from the reply.
3. It applies the held events in arrival order. It skips an event that is
   older than the state it already holds, compared by ``last_updated``.

When the connection closes, the cache keeps its data and sets ``stale``.
Section 18 needs this: rules continue to work while HA Core restarts.

Each state has three times:

- ``last_changed``: the last change of the value.
- ``last_updated``: the last change of the value or of an attribute.
- ``last_reported``: the last report of the entity, also a report with the
  same value and attributes.

HA fires a ``state_reported`` event for a report that changes nothing. HA
Core refuses a WebSocket subscription to that event ("Event filter is
required"). A refused subscription on connect would make the client connect
again in a loop. So the cache does not subscribe. It reads ``last_reported``
again every ``report_refresh_seconds`` instead. The refresh moves only
``last_reported`` and writes nothing to the database.

HA makes the text of a state for ``get_states`` one time. Thus ``get_states``
gives an old ``last_reported`` for a report with the same value (TASK-303).
With the setting ``true_last_reported``, the refresh asks the hagent
integration for the true times (``reported_source``). When the source has no
answer to give, the refresh reads ``get_states``, as with the setting off.
A question names the time ``since``, so an answer holds only the entities that
reported after it. ``since`` moves on only when the cache could use each row:
a row can come before the ``state_changed`` event of its update.
``report_event`` applies a ``state_reported`` event from another source.
``last_reported`` never moves back.

**HA outage** (TASK-136). An HA outage is a time when the cache is not
current: from the construction of the cache to its first load, and from a
disconnect or the start of a load to the end of the next load. With an
attached registry (``attach_registry``), the outage ends only when the
registry loaded after the last connect too. HA can still report entities
as ``unavailable`` for some time after it starts again, so
``OUTAGE_GRACE`` after the end of an outage counts too. The time before
the first load has no grace time: the app started, not HA.
``outage_overlaps`` tells if a time interval touches an outage or its
grace time. ``wait_current`` waits for the end of an outage. The cache
keeps the last ``MAX_OUTAGES`` outages.

A load that fails while the client is connected starts a retry with a
backoff (``RETRY_FIRST_SECONDS`` to ``RETRY_MAX_SECONDS``). One lock
serializes the loads.

**Outage episode.** An episode is a chain of outages: it starts with an
outage, and it continues while the next outage starts before the grace
time of the last one ends. An episode with more than one outage (a
flapping connection) expires after ``OUTAGE_BOUND``. A stuck load (a load of
the states or the registry failed since the last connect, and the outage is
still open) expires ``OUTAGE_BOUND`` after its first failure; this also
covers the outage at app start. The normal load after a connect is not a
failure. A single long disconnect (an HA update or restore)
does not expire: every failure in it has the outage as its cause. The cache
then logs one WARNING, and ``masking`` is False until the episode
ends: ``outage_overlaps`` returns False, and ``wait_current`` returns.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
from collections import deque
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any, Protocol

from hagent_app.config import ConfigError
from hagent_app.ha.client import Event, HAClient, HAError, Subscription

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class State:
    """The state of one entity, as HA reports it."""

    entity_id: str
    state: str
    attributes: Mapping[str, Any]
    last_changed: datetime
    last_updated: datetime
    context: Mapping[str, Any]
    last_reported: datetime

    @classmethod
    def from_ha(cls, data: Mapping[str, Any]) -> State:
        """Build a state from an HA state object.

        HA before 2024.3 sends no ``last_reported``. The state then uses
        ``last_updated``.
        """
        last_updated = _parse_time(data.get("last_updated"))
        return cls(
            entity_id=str(data["entity_id"]),
            state=str(data.get("state", "")),
            attributes=MappingProxyType(dict(data.get("attributes") or {})),
            last_changed=_parse_time(data.get("last_changed"), last_updated),
            last_updated=last_updated,
            context=MappingProxyType(dict(data.get("context") or {})),
            last_reported=_parse_time(data.get("last_reported"), last_updated),
        )


def _parse_states(
    raw: list[dict[str, Any]], old: Mapping[str, State]
) -> dict[str, State]:
    """The states of ``get_states``. ``last_reported`` does not move back: the
    state in ``old`` can have a later one for the same update."""
    states = {state.entity_id: state for state in map(State.from_ha, raw)}
    for entity_id, state in states.items():
        known = old.get(entity_id)
        if (
            known is not None
            and known.last_updated == state.last_updated
            and known.last_reported > state.last_reported
        ):
            states[entity_id] = replace(state, last_reported=known.last_reported)
    return states


@dataclass(frozen=True, slots=True)
class ReportedTimes:
    """The true times of the entities that reported the same value again.

    ``started`` is the time of HA at the start of the read, in Unix seconds:
    the ``since`` of the next question. Each row has the entity ID,
    ``last_updated`` and ``last_reported``, in Unix seconds.
    """

    started: float
    rows: list[Any]


def _parse_rows(rows: list[Any]) -> list[tuple[str, datetime, datetime]]:
    """The rows of ``ReportedTimes``, without the bad ones."""
    out = []
    for row in rows:
        try:
            entity_id, updated, reported = row
            times = (
                datetime.fromtimestamp(updated, UTC),
                datetime.fromtimestamp(reported, UTC),
            )
        except TypeError, ValueError, OverflowError, OSError:
            continue
        if isinstance(entity_id, str):
            out.append((entity_id, *times))
    return out


# The rows that the cache applies before the event loop runs again.
ROWS_PER_STEP = 500


def _parse_time(value: Any, default: datetime | None = None) -> datetime:
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    if default is not None:
        return default
    msg = f"HA state has no valid time: {value!r}"
    raise ValueError(msg)


# The refresh reads every state from HA, so a short interval loads HA and
# the event loop. 0 turns the refresh off.
MIN_REFRESH_SECONDS = 10.0
DEFAULT_REFRESH_SECONDS = 300.0

# After the end of an HA outage, HA can still report entities as
# ``unavailable`` while its integrations start. A failure in this time
# counts as an outage failure too (TASK-136).
OUTAGE_GRACE = timedelta(minutes=2)
# The ended outages that the cache keeps for ``outage_overlaps``.
MAX_OUTAGES = 32
# The longest outage episode that hides handler failures. After it, the
# failures count as agent errors again.
OUTAGE_BOUND = timedelta(minutes=15)
# The backoff of a load that failed while the client is connected.
RETRY_FIRST_SECONDS = 5.0
RETRY_MAX_SECONDS = 60.0
# Parts of a failure reason that name an HA outage: the state or registry
# data was not current, or HA was not connected. Not ``ha_error``: that is
# also a service call that HA refused while it was up.
OUTAGE_CAUSES = (
    "states_unavailable",
    "registry_unavailable",
    "ha_unavailable",
    "HAConnectionError",
)


class RegistryView(Protocol):
    """The part of the HA registry that the outage view needs."""

    @property
    def synced(self) -> bool:
        """True when the registry loaded after the last connect."""

    def add_reload_listener(self, listener: Callable[[Any], Awaitable[None]]) -> None:
        """Call ``listener(snapshot)`` after each successful reload."""

    @property
    def load_failed(self) -> bool:
        """True when a load failed since the last connect and no load
        worked after it."""


class OutageView(Protocol):
    """The HA outage interface of the state cache (TASK-136)."""

    @property
    def current(self) -> bool:
        """True when the cache matches HA: no HA outage now."""

    @property
    def masking(self) -> bool:
        """False when the outage episode expired (``OUTAGE_BOUND``)."""

    def last_recovery(self) -> datetime | None:
        """The end of the grace time of the last HA outage, or ``None``."""

    async def wait_current(self) -> None:
        """Wait until the HA outage ends."""

    def outage_overlaps(self, start: datetime, end: datetime) -> bool:
        """True if ``[start, end]`` touches an HA outage or its grace time."""


@dataclass(frozen=True, slots=True)
class StatesConfig:
    """The ``states`` section of the app options.

    ``report_refresh_seconds`` is the interval of the ``last_reported``
    refresh: 0 (off) or at least ``MIN_REFRESH_SECONDS``.
    """

    report_refresh_seconds: float = DEFAULT_REFRESH_SECONDS

    def __post_init__(self) -> None:
        value: object = self.report_refresh_seconds
        if isinstance(value, bool) or not isinstance(value, int | float):
            msg = "states.report_refresh_seconds must be a number"
            raise ConfigError(msg)
        if not math.isfinite(value) or value < 0 or 0 < value < MIN_REFRESH_SECONDS:
            msg = (
                "states.report_refresh_seconds must be 0 (off) or at least "
                f"{MIN_REFRESH_SECONDS:g}"
            )
            raise ConfigError(msg)


class StateCache:
    """A current copy of all HA entity states."""

    def __init__(
        self,
        client: HAClient,
        report_refresh_seconds: float = DEFAULT_REFRESH_SECONDS,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._client = client
        self._now = now
        # The start of the outage now, or ``None`` while the cache is
        # current. The cache is not current before its first load.
        self._down_since: datetime | None = now()
        # The ended outages: start, end and grace time.
        self._outages: deque[tuple[datetime, datetime, timedelta]] = deque(
            maxlen=MAX_OUTAGES
        )
        self._current = asyncio.Event()
        # True until the first outage end: that end has no grace time.
        self._starting = True
        # The start of the open outage episode, and whether it expired.
        self._episode: datetime | None = None
        # The count of outages in the open episode.
        self._episode_outages = 0
        self._expired = False
        # The first failed load (states or registry) since the last
        # connect, while the outage is open: the start of a stuck load.
        self._failed_since: datetime | None = None
        self._bound_timer: asyncio.TimerHandle | None = None
        self._registry: RegistryView | None = None
        self._lock = asyncio.Lock()
        self._retry_task: asyncio.Task[None] | None = None
        self.refresh_seconds = report_refresh_seconds
        # The true times (TASK-303): the link sets it. It gets ``since`` and
        # returns ``None`` when it cannot ask.
        self.reported_source: (
            Callable[[float | None], Awaitable[ReportedTimes | None]] | None
        ) = None
        self._since: float | None = None
        self._refresh_now = asyncio.Event()
        # Consecutive failed refreshes, for the log rate limit.
        self._refresh_failures = 0
        self._refresh_task: asyncio.Task[None] | None = None
        self._states: dict[str, State] = {}
        self._watchers: dict[asyncio.Event, set[str]] = {}
        self._held: list[Event] | None = None
        self._ready = asyncio.Event()
        self._sub: Subscription | None = None
        # True after HA refused the subscription: the next load subscribes
        # again before it reads the states.
        self._refused = False
        self._synced = False

    @property
    def ready(self) -> bool:
        """True after the first full load."""
        return self._ready.is_set()

    @property
    def stale(self) -> bool:
        """True when the cache may not match HA.

        The cache is stale when the client has no connection, or when the
        last load after a connect did not finish.
        """
        return not self._client.connected or not self._synced

    async def wait_ready(self) -> None:
        """Wait until the first full load is complete.

        Wrap the call in ``asyncio.timeout`` to limit the wait.
        """
        await self._ready.wait()

    @property
    def current(self) -> bool:
        """True when the cache is loaded and matches HA, and the attached
        registry loaded after the last connect: no HA outage."""
        registry = self._registry
        return self.ready and not self.stale and (registry is None or registry.synced)

    @property
    def masking(self) -> bool:
        """False when the outage episode expired: then no failure counts
        as an outage failure, and nothing waits for HA."""
        self._check_bound()
        return not self._expired

    def last_recovery(self) -> datetime | None:
        """The end of the grace time of the last HA outage, or ``None``.
        The outage at app start does not count."""
        ends = [e + g for _s, e, g in self._outages if g]
        return max(ends) if ends else None

    def attach_registry(self, registry: RegistryView) -> None:
        """Let the outage end only when ``registry`` loaded after the last
        connect too (TASK-136)."""
        self._registry = registry
        registry.add_reload_listener(self._registry_loaded)
        if not registry.synced and self._down_since is None:
            # The app starts: the registry did not load yet.
            self._starting = not any(g for _s, _e, g in self._outages)
            self._outage_starts()

    async def _registry_loaded(self, _snapshot: object) -> None:
        self._check_end()

    async def wait_current(self) -> None:
        """Wait until the HA outage ends (``current``).

        Wrap the call in ``asyncio.timeout`` to limit the wait.
        """
        while not self.current and self.masking:
            self._current.clear()
            await self._current.wait()

    def outage_overlaps(self, start: datetime, end: datetime) -> bool:
        """True if ``[start, end]`` touches an HA outage or the
        ``OUTAGE_GRACE`` after its end."""
        if not self.masking:
            return False
        if self._down_since is not None and end >= self._down_since:
            return True
        if not self.current:
            # The client lost the connection, and the listener did not
            # run yet.
            return True
        return any(s <= end and start <= e + g for s, e, g in self._outages)

    def _outage_starts(self) -> None:
        self._current.clear()
        if self._down_since is None:
            # End an old episode first: its grace time can be over.
            self._check_bound()
            now = self._now()
            self._down_since = now
            if self._episode is None:
                self._episode = now
                self._episode_outages = 0
                self._start_bound_timer()
            self._episode_outages += 1
            _LOG.info("HA outage: the state cache is not current")

    def _check_end(self) -> None:
        """End the outage when the cache and the registry are current."""
        if self.current:
            self._outage_ends()

    def _outage_ends(self) -> None:
        if self._down_since is not None:
            now = self._now()
            # The first load ends the start of the app: no grace time.
            grace = timedelta(0) if self._starting else OUTAGE_GRACE
            self._outages.append((self._down_since, now, grace))
            _LOG.info(
                "HA outage ended after %.0f s",
                (now - self._down_since).total_seconds(),
            )
            self._down_since = None
        self._starting = False
        self._current.set()

    def _check_bound(self) -> None:
        """End the open episode, or let it expire after ``OUTAGE_BOUND``."""
        now = self._now()
        if self._down_since is None:
            last = self._outages[-1] if self._outages else None
            if last is None or now > last[1] + last[2]:
                if self._expired:
                    _LOG.info("HA outage episode ended")
                self._episode = None
                self._episode_outages = 0
                self._expired = False
                self._failed_since = None
                return
        if self._expired:
            return
        registry = self._registry
        if (
            self._failed_since is None
            and self._down_since is not None
            and self._client.connected
            and registry is not None
            and registry.load_failed
        ):
            self._failed_since = now
        # Only a stuck load (a load failed since the connect, and the outage
        # is still open) or a flapping connection (more than one outage)
        # expires. A single disconnect does not, also not while the first
        # load after it runs (see "Outage episode").
        stuck = (
            self._down_since is not None
            and self._client.connected
            and self._failed_since is not None
            and now - self._failed_since >= OUTAGE_BOUND
        )
        flapping = (
            self._episode is not None
            and self._episode_outages > 1
            and now - self._episode >= OUTAGE_BOUND
        )
        if stuck or flapping:
            since = (self._failed_since if stuck else self._episode) or now
            self._expired = True
            _LOG.warning(
                "HA data not current for %.0f min (since %s, %s): handler "
                "failures count as agent errors again, and invocations do "
                "not wait for HA",
                (now - since).total_seconds() / 60,
                since.isoformat(),
                "a load keeps failing" if stuck else "repeated outages",
            )
            # The waiting invocations run now.
            self._current.set()

    def _start_bound_timer(self) -> None:
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()
            if self._bound_timer is not None:
                self._bound_timer.cancel()
            self._bound_timer = loop.call_later(
                OUTAGE_BOUND.total_seconds() + 1, self._check_bound
            )

    def watch(self, entities: set[str], wake: asyncio.Event) -> Callable[[], None]:
        """Wake a reader after an update, a removal or a change of connection."""
        self._watchers[wake] = entities

        def remove() -> None:
            self._watchers.pop(wake, None)

        return remove

    def _changed(self, entity: str | None = None) -> None:
        for wake, entities in self._watchers.items():
            if entity is None or entity in entities:
                wake.set()

    def get(self, entity_id: str) -> State | None:
        """Return the state of one entity, or ``None``."""
        return self._states.get(entity_id)

    def __contains__(self, entity_id: object) -> bool:
        return entity_id in self._states

    def __iter__(self) -> Iterator[State]:
        return iter(list(self._states.values()))

    def __len__(self) -> int:
        return len(self._states)

    async def start(self) -> None:
        """Subscribe to state changes and load the states on each connect."""
        self._client.add_connect_listener(self._reload)
        self._client.add_disconnect_listener(self._on_disconnect)
        await self._subscribe()
        if self.refresh_seconds > 0:
            self._refresh_task = asyncio.create_task(self._refresh_loop())
        if self._client.connected:
            await self._reload()

    async def _subscribe(self) -> None:
        self._sub = await self._client.subscribe_events(
            self._on_event, "state_changed", on_refused=self._on_refused
        )
        self._refused = False

    def _on_refused(self, _sub: Subscription, err: HAError) -> None:
        """HA refused the subscription after a connect. Without it, the cache
        gets no changes, so it must not say that it is current. The load
        after the connect subscribes again; when that fails too, the retry
        repeats it, as for each other failure of a load."""
        self._sub = None
        self._refused = True
        self._synced = False
        _LOG.error("the state cache gets no state changes from HA: %s", err)

    async def stop(self) -> None:
        """Remove the subscription and stop the refresh and the retry."""
        self._refused = False
        if self._bound_timer is not None:
            self._bound_timer.cancel()
            self._bound_timer = None
        await self._cancel_retry()
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._refresh_task
            self._refresh_task = None
        if self._sub is not None:
            await self._sub.unsubscribe()
            self._sub = None

    async def _on_disconnect(self) -> None:
        self._synced = False
        self._changed()
        self._outage_starts()
        await self._cancel_retry()

    async def _reload(self) -> None:
        """Load all states after a connect. On a failure, start the retry
        and raise again, so that the client logs the failure."""
        await self._cancel_retry()
        self._synced = False
        self._failed_since = None
        self._outage_starts()
        try:
            async with self._lock:
                await self._load()
        except asyncio.CancelledError:
            raise
        except Exception:
            self._load_failed()
            self._start_retry()
            raise

    async def _load(self) -> None:
        self._synced = False
        self._since = None
        self._held = []
        try:
            if self._refused:
                await self._subscribe()
            raw = await self._client.get_states()
            # 4,000 states need about 60 ms. The thread lets the event loop run
            # (TASK-188). ``_held`` keeps the changes of this time.
            states = await asyncio.to_thread(_parse_states, raw, self._states)
            held, self._held = self._held, None
            self._states = states
            for event in held:
                self._apply(event)
        finally:
            self._held = None
        self._synced = True
        self._ready.set()
        self._changed()
        self._refresh_now.set()
        if self._client.connected:
            self._check_end()
        _LOG.info("state cache loaded %d entities", len(self._states))

    def _load_failed(self) -> None:
        """Note the start of a stuck load (see ``_check_bound``)."""
        if self._failed_since is None and self._down_since is not None:
            self._failed_since = self._now()
        self._check_bound()

    def _start_retry(self) -> None:
        if self._client.connected and (
            self._retry_task is None or self._retry_task.done()
        ):
            self._retry_task = asyncio.create_task(
                self._retry_loop(), name="state-cache-retry"
            )

    async def _cancel_retry(self) -> None:
        task, self._retry_task = self._retry_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _retry_loop(self) -> None:
        """Load the states again while the client is connected and the
        last load failed (TASK-136)."""
        delay = RETRY_FIRST_SECONDS
        while True:
            await asyncio.sleep(delay)
            self._check_bound()
            if not self._client.connected or self._synced:
                return
            try:
                async with self._lock:
                    await self._load()
            except asyncio.CancelledError:
                raise
            except Exception as err:
                self._load_failed()
                _LOG.warning("the state cache load failed again: %s", err)
                delay = min(delay * 2, RETRY_MAX_SECONDS)

    def _on_event(self, event: Event) -> None:
        if self._held is not None:
            self._held.append(event)
            return
        self._apply(event)
        entity = (event.get("data") or {}).get("entity_id")
        if isinstance(entity, str):
            self._changed(entity)

    def _apply(self, event: Event) -> None:
        data = event.get("data") or {}
        if event.get("event_type") == "state_reported":
            self._apply_report(data)
            return
        entity_id = data.get("entity_id")
        if not isinstance(entity_id, str):
            return
        current = self._states.get(entity_id)
        new = data.get("new_state")
        try:
            if new is None:
                fired = _parse_time(event.get("time_fired"))
                if current is not None and current.last_updated <= fired:
                    del self._states[entity_id]
                return
            state = State.from_ha(new)
        except KeyError, ValueError:
            _LOG.warning("bad state_changed event for %s", entity_id)
            return
        if current is None or state.last_updated > current.last_updated:
            self._states[entity_id] = state
        elif state.last_updated == current.last_updated:
            # The same update again, for example a held event after the
            # load. Keep the later report.
            if current.last_reported > state.last_reported:
                state = replace(state, last_reported=current.last_reported)
            self._states[entity_id] = state

    def report_event(self, event: Event) -> None:
        """Apply one HA ``state_reported`` event.

        The event data has ``entity_id``, ``last_reported`` and
        ``new_state``. The event moves only ``last_reported``, and only when
        the cached state is the same update (same ``last_updated``). During
        a load, the cache holds the event like a ``state_changed`` event.
        """
        self._on_event({**event, "event_type": "state_reported"})

    def _apply_report(self, data: Mapping[str, Any]) -> None:
        new = data.get("new_state")
        if not isinstance(new, Mapping):
            return
        try:
            entity_id = str(data["entity_id"])
            last_updated = _parse_time(new.get("last_updated"))
            reported = _parse_time(
                data.get("last_reported") or new.get("last_reported")
            )
        except KeyError, ValueError:
            _LOG.warning("bad state_reported event")
            return
        self._report(entity_id, last_updated, reported)

    def _report(
        self, entity_id: str, last_updated: datetime, reported: datetime
    ) -> bool:
        """Move ``last_reported`` of the same update. False when the report is
        of an update that the cache does not have yet."""
        current = self._states.get(entity_id)
        if current is None or current.last_updated < last_updated:
            return False
        if current.last_updated == last_updated and reported > current.last_reported:
            self._states[entity_id] = replace(current, last_reported=reported)
        return True

    def _loading(self) -> bool:
        return self._held is not None

    def refresh_soon(self) -> None:
        """Ask the source for all true times now: the setting or the link is
        new."""
        self._since = None
        self._refresh_now.set()

    async def refresh_reported(self, *, source_only: bool = False) -> None:
        """Read ``last_reported`` of every entity again from HA.

        The refresh changes no value, attribute or other time. It skips an
        entity whose ``last_updated`` differs from the cache: the
        ``state_changed`` event decides for that entity.
        """
        if self._loading() or not self._synced:
            return
        since = self._since
        source = self.reported_source
        times = None if source is None else await source(since)
        if times is not None:
            await self._apply_times(times, since)
            return
        if source_only or self._loading() or not self._synced:
            return
        raw = await self._client.get_states()
        if self._loading():
            return
        for item in raw:
            try:
                entity_id = str(item["entity_id"])
                last_updated = _parse_time(item.get("last_updated"))
                reported = _parse_time(item.get("last_reported"), last_updated)
            except KeyError, ValueError:
                continue
            self._report(entity_id, last_updated, reported)

    async def _apply_times(self, times: ReportedTimes, since: float | None) -> None:
        rows = await asyncio.to_thread(_parse_rows, times.rows)
        complete = True
        for at in range(0, len(rows), ROWS_PER_STEP):
            if self._loading():
                return
            for row in rows[at : at + ROWS_PER_STEP]:
                complete = self._report(*row) and complete
            await asyncio.sleep(0)
        # A new load or ``refresh_soon`` cleared ``_since`` during the question:
        # the next question then asks for all times.
        if complete and self._since == since and not self._loading():
            self._since = times.started

    async def _refresh_loop(self) -> None:
        while True:
            # Only the source gets a question between two intervals.
            source_only = False
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self.refresh_seconds):
                    await self._refresh_now.wait()
                    source_only = True
            self._refresh_now.clear()
            if not self._client.connected:
                continue
            try:
                await self.refresh_reported(source_only=source_only)
            except asyncio.CancelledError:
                raise
            except Exception as err:
                self._refresh_failed(err)
            else:
                if self._refresh_failures:
                    _LOG.info(
                        "last_reported refresh works again after %d failures",
                        self._refresh_failures,
                    )
                    self._refresh_failures = 0

    def _refresh_failed(self, err: Exception) -> None:
        """Log a failed refresh: a warning on the first failure, then one
        line for each power-of-two count (2, 4, 8, ...)."""
        self._refresh_failures += 1
        count = self._refresh_failures
        if count == 1:
            _LOG.warning("last_reported refresh failed: %s", err)
        elif count & (count - 1) == 0:
            _LOG.warning("last_reported refresh failed %d times: %s", count, err)
