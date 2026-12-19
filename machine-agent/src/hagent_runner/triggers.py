"""The triggers of ``agent.toml`` in the machine (design-machine 20.3).

Nothing in the machine can make a trigger of the app (section 18.14). So
the runner runs the triggers of a repository itself:

- A time trigger gets a local timer: ``cron`` in the time zone of HA,
  ``every_seconds`` from the start of the child, or ``at`` once.
- An event trigger gets a subscription on the HA WebSocket of the channel.
  The channel filters each event by the read scope (section 5.2).

The data of each invocation has the form of the app scheduler
(``hagent_app.scheduler.component``): the blocks ``trigger`` and
``schedule`` (time) or ``trigger`` and ``subscription`` with ``changes`` or
``events`` (event), and the caller keys ``trigger_id`` and ``schedule_id``.
The ID in each block is the ID of ``agent.toml``. ``item_id`` is
``<repo>/<id>``: the runner has no store item.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

from hagent_runner.cron import Cron
from hagent_runner.spec import Trigger

# The most changes of one delivery (``scheduler.max_changes_per_delivery``).
MAX_CHANGES = 10
_TIME_FIELDS = ("cron", "every_seconds")
_EVENT_FIELDS = (
    "entity_ids",
    "event_type",
    "radio_events",
    "identity",
    "address",
    "first",
    "reasons",
)
# The radio triggers (TASK-254.4). The values and the rules are those of
# the app scheduler (``hagent_app.scheduler.specs``): the runner cannot
# import the app.
RADIO_EVENT_TYPE = "hagent.radio"
RADIO_UNFILTERED_DEBOUNCE_SECONDS = 60.0
RADIO_MAX_WAIT_FACTOR = 10
RADIO_MIN_MAX_WAIT_SECONDS = 60.0


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def time_kind(spec: Mapping[str, Any]) -> str:
    """``timer`` (a one-off), ``cron`` or ``interval``."""
    if "cron" in spec:
        return "cron"
    if "every_seconds" in spec:
        return "interval"
    return "timer"


def spec_block(
    trigger: Trigger, item_id: str, debounce: float | None = None
) -> dict[str, Any]:
    """The trigger block of a delivery (``scheduler.component.spec_block``)."""
    spec = trigger.spec
    block: dict[str, Any] = {
        "id": trigger.id,
        "item_id": item_id,
        "type": spec["type"],
        "deliver": spec.get("deliver", "code"),
    }
    if spec.get("review"):
        block["review"] = True
    for key in ("instructions", "note"):
        if spec.get(key):
            block[key] = spec[key]
    for key in _TIME_FIELDS if spec["type"] == "time" else _EVENT_FIELDS:
        if key in spec:
            block[key] = spec[key]
    if spec["type"] == "time" and "at" in spec:
        block["at"] = spec["at"]
    if spec["type"] == "event" and debounce is not None:
        block["debounce_seconds"] = debounce
    if "data" in spec:
        block["data"] = spec["data"]
    return block


def schedule_payload(
    trigger: Trigger, item_id: str, due: datetime, count: int
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The data and the caller of one run of a time trigger."""
    spec = trigger.spec
    schedule: dict[str, Any] = {
        "id": trigger.id,
        "type": time_kind(spec),
        "due_at": _iso(due),
        "missed_count": count,
        "item_id": item_id,
    }
    for key in ("cron", "every_seconds", "note"):
        if key in spec:
            schedule[key] = spec[key]
    block = spec_block(trigger, item_id)
    block["due_at"] = _iso(due)
    block["missed_count"] = count
    data: dict[str, Any] = {"schedule": schedule, "trigger": block}
    if "data" in spec:
        data["data"] = spec["data"]
    caller: dict[str, Any] = {"schedule_id": item_id, "trigger_id": item_id}
    if spec.get("review"):
        data["review"] = {"reason": "schedule"}
        caller["review"] = "schedule"
    return data, caller


def _slim(state: Any) -> dict[str, Any] | None:
    if not isinstance(state, Mapping):
        return None
    updated = state.get("last_updated")
    return {
        "state": state.get("state"),
        "attributes": state.get("attributes") or {},
        "last_changed": state.get("last_changed") or updated,
        "last_updated": updated,
        "last_reported": state.get("last_reported") or updated,
    }


@dataclass(slots=True)
class Change:
    """One event for an event trigger, and whether this repository made it."""

    event: dict[str, Any]
    own: bool


def event_payload(
    trigger: Trigger,
    item_id: str,
    changes: list[Change],
    debounce: float,
    count: int | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The data and the caller of one delivery of an event trigger.
    ``count`` is the number of events of the delivery when ``changes``
    holds only the newest of them (default: ``len(changes)``)."""
    event_type = (
        RADIO_EVENT_TYPE
        if trigger.spec.get("radio_events")
        else str(trigger.spec.get("event_type") or "state_changed")
    )
    items: list[dict[str, Any]] = []
    for change in changes[-MAX_CHANGES:]:
        data = change.event.get("data") or {}
        entry: dict[str, Any] = {
            "origin": "agent" if change.own else "external",
            "own": change.own,
            "time": change.event.get("time_fired"),
        }
        if event_type == "state_changed":
            entry["entity_id"] = data.get("entity_id")
            entry["old_state"] = _slim(data.get("old_state"))
            entry["new_state"] = _slim(data.get("new_state"))
        else:
            entry["data"] = data
        items.append(entry)
    payload: dict[str, Any] = {
        "subscription": {
            "id": trigger.id,
            "event_type": event_type,
            "item_id": item_id,
        },
        "trigger": spec_block(trigger, item_id, debounce),
        "count": len(changes) if count is None else max(count, len(changes)),
        "changes" if event_type == "state_changed" else "events": items,
    }
    return payload, {"subscription_id": item_id, "trigger_id": item_id}


def context_of(event: Mapping[str, Any]) -> str | None:
    """The HA context ID of an event (of its new state for a state change)."""
    data = event.get("data") or {}
    new_state = data.get("new_state") if isinstance(data, Mapping) else None
    for holder in (new_state, event):
        context = holder.get("context") if isinstance(holder, Mapping) else None
        if isinstance(context, Mapping) and isinstance(context.get("id"), str):
            return str(context["id"])
    return None


def next_due(
    trigger: Trigger, after: datetime, zone: tzinfo, started: datetime
) -> datetime | None:
    """The next run of a time trigger after ``after``, or ``None``."""
    spec = trigger.spec
    if "cron" in spec:
        return Cron.parse(str(spec["cron"])).next_after(after, zone)
    if "every_seconds" in spec:
        step = timedelta(seconds=int(spec["every_seconds"]))
        passed = max(0, int((after - started) / step))
        due = started + step * (passed + 1)
        return due if due > after else due + step
    at = datetime.fromisoformat(str(spec["at"]))
    return at if at > after else None


type Fire = Callable[[Trigger, datetime], None]


@dataclass(slots=True)
class TimeTriggers:
    """A thread that fires the time triggers of one repository."""

    triggers: list[Trigger]
    zone: tzinfo
    fire: Fire
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    _due: dict[str, datetime] = field(default_factory=dict)
    _stop: threading.Event = field(default_factory=threading.Event)
    _started: datetime = field(default_factory=lambda: datetime.now(UTC))

    def start(self) -> threading.Thread:
        started = self.clock()
        self._started = started
        for trigger in self.triggers:
            due = next_due(trigger, started, self.zone, started)
            if due is not None:
                self._due[trigger.id] = due
        thread = threading.Thread(
            target=self._loop, name="hagent-runner-timers", daemon=True
        )
        thread.start()
        return thread

    def stop(self) -> None:
        self._stop.set()

    def due_times(self) -> dict[str, datetime]:
        return dict(self._due)

    def _loop(self) -> None:
        by_id = {t.id: t for t in self.triggers}
        while not self._stop.is_set() and self._due:
            ident, due = min(self._due.items(), key=lambda kv: kv[1])
            wait = (due - self.clock()).total_seconds()
            if wait > 0:
                self._stop.wait(min(wait, 60.0))
                continue
            trigger = by_id[ident]
            self.fire(trigger, due)
            later = next_due(trigger, max(due, self.clock()), self.zone, self._started)
            if later is None:
                del self._due[ident]
            else:
                self._due[ident] = later


# The longest hold of the changes of a trigger while a service call or an
# output write of the repository waits for its answer (section 20.3).
OWN_WAIT = 2.0


@dataclass(slots=True)
class EventTriggers:
    """The debounce buffers of the event triggers of one repository.

    ``feed`` takes each HA event. A trigger collects the matching events.
    Its first event starts a timer of ``debounce`` seconds. When it ends,
    ``deliver`` gets the collected changes (``scheduler._flush``). With a
    debounce of 0, ``feed`` delivers at once, with no timer.

    ``own`` needs the context ID of each call of the repository. HA sends
    the state change of a call before the answer with the context ID. So
    while ``busy()`` is true (a call or write waits for its answer), the
    trigger holds its changes. ``release`` (the end of the last call)
    delivers them, or the hold ends after ``own_wait`` seconds.
    """

    triggers: list[Trigger]
    debounce: float
    deliver: Callable[[Trigger, list[Change]], None]
    is_own: Callable[[Mapping[str, Any]], bool] = lambda _event: False
    busy: Callable[[], bool] = lambda: False
    own_wait: float = OWN_WAIT
    _pending: dict[str, list[Change]] = field(default_factory=dict)
    _timers: dict[str, threading.Timer] = field(default_factory=dict)
    # The triggers whose debounce ended while a call was in flight, with
    # the timer of the longest hold.
    _held: dict[str, threading.Timer | None] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def event_types(self) -> list[str]:
        """The event types to subscribe to, each once."""
        found = {
            str(t.spec.get("event_type") or "state_changed") for t in self.triggers
        }
        return sorted(found)

    def effective_debounce(self, trigger: Trigger) -> float:
        value = trigger.spec.get("debounce_seconds")
        return max(float(value) if value is not None else 0.0, self.debounce)

    def _matches(self, trigger: Trigger, event: Mapping[str, Any]) -> bool:
        event_type = event.get("event_type")
        wanted = trigger.spec.get("event_type")
        if wanted is not None:
            return bool(event_type == wanted)
        if event_type != "state_changed":
            return False
        data = event.get("data") or {}
        entity_id = data.get("entity_id") if isinstance(data, Mapping) else None
        return entity_id in (trigger.spec.get("entity_ids") or ())

    def feed(self, event: Mapping[str, Any]) -> None:
        """Take one HA event. ``feed`` runs on the reader thread of the
        WebSocket, which also reads the answers of the calls: it must never
        wait for a call."""
        for trigger in self.triggers:
            if not self._matches(trigger, event):
                continue
            debounce = self.effective_debounce(trigger)
            timer: threading.Timer | None = None
            with self._lock:
                self._pending.setdefault(trigger.id, []).append(
                    Change(dict(event), own=False)
                )
                if trigger.id in self._timers or trigger.id in self._held:
                    continue
                if debounce > 0:
                    timer = threading.Timer(debounce, self.flush, (trigger,))
                    timer.daemon = True
                    self._timers[trigger.id] = timer
            if timer is None:
                self.flush(trigger)
            else:
                timer.start()

    def flush(self, trigger: Trigger, *, force: bool = False) -> None:
        """Deliver the collected changes. ``own`` is decided here, not in
        ``feed``: HA sends the state change of a service call before the
        result of the call, so the context ID of the call is known only
        later. While a call is in flight, the trigger holds the changes
        until ``release`` or for at most ``own_wait`` seconds (``force``)."""
        with self._lock:
            self._timers.pop(trigger.id, None)
            # Mark the hold before the check of ``busy``: a call that ends
            # after the check then finds the trigger in ``release``.
            self._held.setdefault(trigger.id, None)
        if not force and self.busy():
            with self._lock:
                if trigger.id in self._held and self._held[trigger.id] is None:
                    hold = threading.Timer(
                        self.own_wait, self.flush, (trigger,), {"force": True}
                    )
                    hold.daemon = True
                    self._held[trigger.id] = hold
                    hold.start()
            return
        with self._lock:
            if trigger.id not in self._held:
                return  # an other flush delivered the changes
            limit = self._held.pop(trigger.id)
            changes = self._pending.pop(trigger.id, [])
        if limit is not None:
            limit.cancel()
        for change in changes:
            change.own = self.is_own(change.event)
        if not trigger.spec.get("include_own_writes", False):
            changes = [c for c in changes if not c.own]
        if changes:
            self.deliver(trigger, changes)

    def release(self) -> None:
        """The last call in flight has its answer: deliver the held
        changes."""
        with self._lock:
            held = [t for t in self.triggers if t.id in self._held]
        for trigger in held:
            self.flush(trigger)

    def stop(self) -> None:
        with self._lock:
            timers = list(self._timers.values())
            timers += [t for t in self._held.values() if t is not None]
            self._timers.clear()
            self._held.clear()
        for timer in timers:
            timer.cancel()


# ------------------------------------------------------------------ radio


def radio_debounce_floor(spec: Mapping[str, Any]) -> float:
    """The debounce floor of a radio trigger: ``device_new`` and
    ``device_gone`` without an ``identity`` or ``address`` filter get
    ``RADIO_UNFILTERED_DEBOUNCE_SECONDS``."""
    kinds = set(spec.get("radio_events") or ())
    if not kinds & {"device_new", "device_gone"}:
        return 0.0
    if spec.get("identity") is not None or spec.get("address") is not None:
        return 0.0
    return RADIO_UNFILTERED_DEBOUNCE_SECONDS


def radio_max_wait(debounce: float) -> float:
    """The longest wait of a radio trigger from its first pending event."""
    return max(debounce * RADIO_MAX_WAIT_FACTOR, RADIO_MIN_MAX_WAIT_SECONDS)


def radio_passes(spec: Mapping[str, Any], data: Mapping[str, Any]) -> bool:
    """True when a radio event passes the filters of a radio trigger.
    ``first`` applies to ``device_new`` only, and ``reasons`` to the gone
    kinds only."""
    kind = data.get("kind")
    if kind not in (spec.get("radio_events") or ()):
        return False
    identity = spec.get("identity")
    if identity is not None and data.get("identity_id") != identity:
        return False
    address = spec.get("address")
    if address is not None and str(data.get("address") or "").upper() != address:
        return False
    if spec.get("first") and kind == "device_new" and not data.get("first"):
        return False
    reasons = spec.get("reasons")
    return not (
        reasons is not None
        and kind in {"device_gone", "identity_gone"}
        and data.get("reason") not in reasons
    )


def radio_event(data: Mapping[str, Any]) -> dict[str, Any]:
    """The event form of one radio event of ``/radio/events`` (as
    ``scheduler.component.radio_event`` of the app)."""
    at = data.get("at")
    fired = (
        datetime.fromtimestamp(at, UTC).isoformat()
        if isinstance(at, int | float)
        else None
    )
    return {"event_type": RADIO_EVENT_TYPE, "data": dict(data), "time_fired": fired}


def radio_kinds(triggers: list[Trigger]) -> list[str]:
    """The kinds that the radio triggers need, each once."""
    found: set[str] = set()
    for trigger in triggers:
        found.update(trigger.spec.get("radio_events") or ())
    return sorted(found)


@dataclass(slots=True)
class _Pending:
    """The pending events of one radio trigger."""

    changes: list[Change] = field(default_factory=list)
    # All the events since the last delivery; ``changes`` keeps the newest
    # ``MAX_CHANGES`` of them.
    count: int = 0
    first: float = 0.0
    due: float = 0.0
    # The timer and its generation: a timer of an older generation does
    # nothing when it fires.
    timer: threading.Timer | None = None
    armed: float = 0.0
    generation: int = 0


@dataclass(slots=True)
class RadioTriggers:
    """The debounce of the radio triggers of one repository (design-machine
    20.3, the rule of the app scheduler).

    The debounce is a quiet period: each matching event moves the due time
    to one debounce after it. A steady stream still delivers once
    ``radio_max_wait`` passed after the first pending event. The debounce
    is the spec value, at least ``debounce`` of the configuration and at
    least ``radio_debounce_floor``. A debounce of 0 delivers each event at
    once. ``drop`` forgets the pending events (the scope went).

    Bounds: a trigger keeps the newest ``MAX_CHANGES`` events and counts the
    others, and it has one timer. When the timer fires before the due time
    (the due time moved), it waits again for the rest. ``deliver`` gets the
    trigger, the kept events and the count of all the events."""

    triggers: list[Trigger]
    debounce: float
    deliver: Callable[[Trigger, list[Change], int], None]
    clock: Callable[[], float] = time.monotonic
    _pending: dict[str, _Pending] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    # The number of the last ``drop``: a flush of an older epoch delivers
    # nothing.
    _epoch: int = 0
    _generation: int = 0

    def effective_debounce(self, trigger: Trigger) -> float:
        value = trigger.spec.get("debounce_seconds")
        given = float(value) if value is not None else 0.0
        return max(given, self.debounce, radio_debounce_floor(trigger.spec))

    def feed(self, data: Mapping[str, Any]) -> None:
        """Take one event of ``/radio/events`` (its ``data``)."""
        for trigger in self.triggers:
            if not radio_passes(trigger.spec, data):
                continue
            debounce = self.effective_debounce(trigger)
            change = Change(radio_event(data), own=False)
            if debounce <= 0:
                self.deliver(trigger, [change], 1)
                continue
            self._add(trigger, change, debounce)

    def _add(self, trigger: Trigger, change: Change, debounce: float) -> None:
        now = self.clock()
        old: threading.Timer | None = None
        with self._lock:
            entry = self._pending.get(trigger.id)
            if entry is None:
                entry = self._pending[trigger.id] = _Pending(first=now)
            entry.changes.append(change)
            del entry.changes[:-MAX_CHANGES]
            entry.count += 1
            entry.due = min(now + debounce, entry.first + radio_max_wait(debounce))
            if entry.due <= now:
                # The maximum wait passed: deliver now.
                self._deliver_locked(trigger, entry)
                return
            if entry.timer is not None and entry.armed <= entry.due:
                # The timer fires first and waits again for the rest.
                return
            old = entry.timer
            self._arm(trigger, entry, entry.due - now)
        if old is not None:
            old.cancel()

    def _arm(self, trigger: Trigger, entry: _Pending, wait: float) -> None:
        """Start the one timer of ``trigger`` (under the lock)."""
        self._generation += 1
        entry.generation = self._generation
        entry.armed = self.clock() + wait
        timer = threading.Timer(
            wait, self.flush, (trigger, entry.generation, self._epoch)
        )
        timer.daemon = True
        entry.timer = timer
        timer.start()

    def flush(
        self, trigger: Trigger, generation: int | None = None, epoch: int | None = None
    ) -> None:
        """The timer of ``trigger`` fired: deliver its pending events when
        the due time came, else wait again. A stale timer (an older
        generation, or a timer from before a ``drop``) does nothing. With
        no generation, deliver now."""
        with self._lock:
            entry = self._pending.get(trigger.id)
            if entry is None:
                return
            if epoch is not None and epoch != self._epoch:
                return
            if generation is not None:
                if generation != entry.generation:
                    return
                rest = entry.due - self.clock()
                if rest > 0:
                    self._arm(trigger, entry, rest)
                    return
            self._deliver_locked(trigger, entry)

    def _deliver_locked(self, trigger: Trigger, entry: _Pending) -> None:
        """Deliver under the lock, so that a ``drop`` that runs later
        cannot meet a delivery in progress, and a ``drop`` that ran before
        leaves nothing to deliver."""
        del self._pending[trigger.id]
        if entry.timer is not None:
            entry.timer.cancel()
        self.deliver(trigger, entry.changes, entry.count)

    def pending(self, trigger_id: str) -> tuple[int, int]:
        """The kept events and the count of all the pending events of a
        trigger (for the tests and the logs)."""
        with self._lock:
            entry = self._pending.get(trigger_id)
            return (0, 0) if entry is None else (len(entry.changes), entry.count)

    def drop(self) -> None:
        """Forget each pending event: no delivery."""
        with self._lock:
            self._epoch += 1
            entries = list(self._pending.values())
            self._pending.clear()
        for entry in entries:
            if entry.timer is not None:
                entry.timer.cancel()

    def stop(self) -> None:
        self.drop()
