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
again from ``get_states`` every ``report_refresh_seconds`` instead. The
refresh moves only ``last_reported`` and writes nothing to the database.
``report_event`` applies a ``state_reported`` event from another source.
``last_reported`` never moves back.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from types import MappingProxyType
from typing import Any

from hagent_app.config import ConfigError
from hagent_app.ha.client import Event, HAClient, Subscription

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
    ) -> None:
        self._client = client
        self._refresh_seconds = report_refresh_seconds
        # Consecutive failed refreshes, for the log rate limit.
        self._refresh_failures = 0
        self._refresh_task: asyncio.Task[None] | None = None
        self._states: dict[str, State] = {}
        self._held: list[Event] | None = None
        self._ready = asyncio.Event()
        self._sub: Subscription | None = None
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
        self._sub = await self._client.subscribe_events(self._on_event, "state_changed")
        if self._refresh_seconds > 0:
            self._refresh_task = asyncio.create_task(self._refresh_loop())
        if self._client.connected:
            await self._reload()

    async def stop(self) -> None:
        """Remove the subscription and stop the refresh."""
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

    async def _reload(self) -> None:
        self._synced = False
        self._held = []
        try:
            raw = await self._client.get_states()
            states = {}
            for item in raw:
                state = State.from_ha(item)
                states[state.entity_id] = state
            held, self._held = self._held, None
            self._states = states
            for event in held:
                self._apply(event)
        finally:
            self._held = None
        self._synced = True
        self._ready.set()
        _LOG.info("state cache loaded %d entities", len(self._states))

    def _on_event(self, event: Event) -> None:
        if self._held is not None:
            self._held.append(event)
            return
        self._apply(event)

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
    ) -> None:
        current = self._states.get(entity_id)
        if (
            current is not None
            and current.last_updated == last_updated
            and reported > current.last_reported
        ):
            self._states[entity_id] = replace(current, last_reported=reported)

    def _loading(self) -> bool:
        return self._held is not None

    async def refresh_reported(self) -> None:
        """Read ``last_reported`` of every entity again from HA.

        The refresh changes no value, attribute or other time. It skips an
        entity whose ``last_updated`` differs from the cache: the
        ``state_changed`` event decides for that entity.
        """
        if self._loading() or not self._synced:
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

    async def _refresh_loop(self) -> None:
        while True:
            await asyncio.sleep(self._refresh_seconds)
            if not self._client.connected:
                continue
            try:
                await self.refresh_reported()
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
