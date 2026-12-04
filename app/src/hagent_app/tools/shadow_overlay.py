"""The shadow overlay: a shadow agent reads its own would-be writes (TASK-79).

Terms:

- **Would-be write**: one HA service call of a shadow agent that the app
  recorded and did not send (``tools/shadow.py``).
- **Shadow overlay**: the values that the would-be writes of one agent
  would set in HA. The read paths of that agent show these values in place
  of the live HA values. No other agent sees them.
- **Shadow period**: the time since the agent definition last changed to
  ``mode = "shadow"``. A change to live ends the period.

Only would-be writes of ``ha.call_service`` count. A would-be write counts
if it is in the current shadow period and not older than the age limit
(``DEFAULT_MAX_AGE``). Each read derives the overlay from the table
``code_shadow_writes``, so the overlay survives a restart of the app and
needs no clean-up.

``SERVICE_EFFECTS`` maps the common write services to the state or the
attribute that they set. A would-be write with another service makes the
read show the live HA value and say so (``applied`` false). HA refuses a
value out of ``min`` and ``max`` or an option not in ``options``, and keeps
the value that it had. So a would-be write with such a value keeps the
earlier overlay value, and the marker says so (``refused``). With no
earlier overlay value, the read shows the live HA value (``applied``
false).

A **relative service** sets a value from the current value: ``toggle``,
``input_number.increment`` and ``decrement``, ``input_select.select_next``
and ``select_previous``. The app resolves its effect when it records the
write, from the overlay and live view of that moment, and stores the result
with the row (``Resolved``). A later read uses the stored result, so a later
real HA change does not move it. An absolute service sets the same value at
each read.

The overlay value stays after a later real HA change, by a person or by
another agent, until the would-be write is older than the age limit. The
key ``live`` of the marker shows the real HA value.

The overlay changes read results only. The scope check, the group check
and the data scan read the real state cache. The read paths are:

- ``ha.get_state`` (one entity and a list) and ``ha.find_entities``;
- the ``latest`` map of the invocation data of the code runtime.

``data.changes`` of an event invocation stays the record of the real HA
events. ``ha.get_history`` and ``ha.get_statistics`` read the real HA data.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from hagent_app.tools.base import StateView, ToolContext

# A would-be write older than this does not count.
DEFAULT_MAX_AGE = timedelta(hours=24)
# The most would-be writes that one read looks at, newest first.
MAX_ROWS = 2000
# The name of the marker key in a state.
MARKER = "shadow"
UNMAPPED_NOTE = (
    "hagent cannot tell the value that this service sets; the state is the "
    "live HA value"
)
REFUSED_NOTE = "HA would refuse this value; the state is the live HA value"
REFUSED_KEPT_NOTE = (
    "HA would refuse this value; the state is the value of the earlier would-be write"
)
SHADOW_TOOL = "ha.call_service"
# The key of the resolved effects in the column ``value`` of a row.
RESOLVED_KEY = "resolved"


@dataclass(frozen=True, slots=True)
class WouldBeWrite:
    """One would-be service call of the shadow period, from one row."""

    at: datetime
    service: str
    entities: tuple[str, ...]
    data: Mapping[str, Any]
    # False when the row kept only the size of large arguments.
    complete: bool = True
    # The effects that the app resolved when it recorded a relative service,
    # for each entity (``None``: no effect). ``None``: not resolved.
    resolved: Mapping[str, Effect | None] | None = None


class OverlaySource(Protocol):
    """Reads the would-be writes of one agent (``ShadowLog``)."""

    async def would_be_writes(
        self, agent_id: str, entity_ids: Collection[str], now: datetime
    ) -> Sequence[WouldBeWrite]:
        """The would-be service calls of the current shadow period that name
        one of ``entity_ids``, oldest first. Empty when the current
        definition is not in shadow mode."""
        ...


# ------------------------------------------------------------ service map


@dataclass(frozen=True, slots=True)
class _Value:
    """The current value of an entity: the overlay value, else the live one."""

    state: str | None
    attributes: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Effect:
    """What one service call sets: the state, attributes, or both.

    ``refused`` is true when HA would refuse the call. The call then sets
    nothing.
    """

    state: str | None = None
    attributes: Mapping[str, Any] = field(default_factory=dict)
    refused: bool = False

    def to_data(self) -> dict[str, Any]:
        """The JSON form, for the column ``value`` of a row."""
        data: dict[str, Any] = {
            "state": self.state,
            "attributes": dict(self.attributes),
        }
        if self.refused:
            data["refused"] = True
        return data

    @classmethod
    def from_data(cls, data: Any) -> Effect | None:
        """The effect of a JSON form, or ``None`` for no effect."""
        if not isinstance(data, Mapping):
            return None
        state = data.get("state")
        attributes = data.get("attributes")
        return cls(
            state=state if isinstance(state, str) else None,
            attributes=dict(attributes) if isinstance(attributes, Mapping) else {},
            refused=data.get("refused") is True,
        )


REFUSED = Effect(refused=True)


type EffectFn = Callable[[Mapping[str, Any], _Value], Effect | None]


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _fixed(state: str) -> EffectFn:
    return lambda _data, _now: Effect(state=state)


def _toggle(_data: Mapping[str, Any], now: _Value) -> Effect | None:
    if now.state == "on":
        return Effect(state="off")
    if now.state == "off":
        return Effect(state="on")
    return None


def _number_set(data: Mapping[str, Any], now: _Value) -> Effect | None:
    # HA keeps the value of an input_number as a float.
    value = _number(data.get("value"))
    if value is None:
        return None
    low = _number(now.attributes.get("min"))
    high = _number(now.attributes.get("max"))
    if (low is not None and value < low) or (high is not None and value > high):
        return REFUSED
    return Effect(state=str(value))


def _number_step(sign: int) -> EffectFn:
    def effect(_data: Mapping[str, Any], now: _Value) -> Effect | None:
        value = _number(now.state)
        step = _number(now.attributes.get("step", 1))
        if value is None or step is None:
            return None
        result = value + sign * step
        low = _number(now.attributes.get("min"))
        high = _number(now.attributes.get("max"))
        if (low is not None and result < low) or (high is not None and result > high):
            return Effect(state=str(value))
        return Effect(state=str(result))

    return effect


def _text_set(data: Mapping[str, Any], _now: _Value) -> Effect | None:
    value = data.get("value")
    if value is None or isinstance(value, (dict, list)):
        return None
    return Effect(state=str(value))


def _options(now: _Value) -> list[str] | None:
    options = now.attributes.get("options")
    if not isinstance(options, (list, tuple)) or not options:
        return None
    return [str(o) for o in options]


def _select_option(data: Mapping[str, Any], now: _Value) -> Effect | None:
    option = data.get("option")
    if not isinstance(option, str):
        return None
    options = _options(now)
    if options is not None and option not in options:
        return REFUSED
    return Effect(state=option)


def _select_end(index: int) -> EffectFn:
    def effect(_data: Mapping[str, Any], now: _Value) -> Effect | None:
        options = _options(now)
        return None if options is None else Effect(state=options[index])

    return effect


def _select_move(sign: int) -> EffectFn:
    def effect(data: Mapping[str, Any], now: _Value) -> Effect | None:
        options = _options(now)
        if options is None or now.state not in options:
            return None
        index = options.index(now.state) + sign
        if data.get("cycle", True) is not False:
            index %= len(options)
        else:
            index = min(max(index, 0), len(options) - 1)
        return Effect(state=options[index])

    return effect


_TEMPERATURE_KEYS = ("temperature", "target_temp_high", "target_temp_low")


def _set_temperature(data: Mapping[str, Any], _now: _Value) -> Effect | None:
    # HA keeps a temperature as a float.
    attributes = {
        k: number
        for k in _TEMPERATURE_KEYS
        if (number := _number(data.get(k))) is not None
    }
    mode = data.get("hvac_mode")
    state = mode if isinstance(mode, str) else None
    if not attributes and state is None:
        return None
    return Effect(state=state, attributes=attributes)


def _set_hvac_mode(data: Mapping[str, Any], _now: _Value) -> Effect | None:
    mode = data.get("hvac_mode")
    return Effect(state=mode) if isinstance(mode, str) else None


def _switching(domain: str) -> dict[str, EffectFn]:
    return {
        f"{domain}.turn_on": _fixed("on"),
        f"{domain}.turn_off": _fixed("off"),
        f"{domain}.toggle": _toggle,
    }


SERVICE_EFFECTS: Mapping[str, EffectFn] = {
    "input_number.set_value": _number_set,
    "input_number.increment": _number_step(1),
    "input_number.decrement": _number_step(-1),
    "input_select.select_option": _select_option,
    "input_select.select_first": _select_end(0),
    "input_select.select_last": _select_end(-1),
    "input_select.select_next": _select_move(1),
    "input_select.select_previous": _select_move(-1),
    "input_text.set_value": _text_set,
    **_switching("input_boolean"),
    **_switching("switch"),
    **_switching("light"),
    **_switching("fan"),
    "climate.set_temperature": _set_temperature,
    "climate.set_hvac_mode": _set_hvac_mode,
}

# The services that set a value from the current value. The app resolves
# them when it records the write.
RELATIVE_SERVICES = frozenset(
    {
        "input_number.increment",
        "input_number.decrement",
        "input_select.select_next",
        "input_select.select_previous",
        *(f"{d}.toggle" for d in ("input_boolean", "switch", "light", "fan")),
    }
)


# ------------------------------------------------------------ the overlay


@dataclass(slots=True)
class OverlayEntry:
    """The overlay of one entity: the values that the would-be writes set.

    ``applied`` is false when the newest would-be write used a service that
    ``SERVICE_EFFECTS`` does not map, or a value that HA would refuse. The
    read then shows the live value, and ``note`` says why. ``refused`` is
    true when the newest would-be write used a value that HA would refuse,
    and the entry keeps the value of an earlier write.
    """

    entity_id: str
    at: datetime
    service: str
    applied: bool = True
    note: str = UNMAPPED_NOTE
    refused: bool = False
    state: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    def marker(self, live: Mapping[str, Any]) -> dict[str, Any]:
        """The ``shadow`` key of a state: what the overlay changed, and the
        live HA values that it replaced."""
        marker: dict[str, Any] = {
            "at": self.at.isoformat(),
            "service": self.service,
            "applied": self.applied,
        }
        if not self.applied:
            marker["note"] = self.note
            return marker
        if self.refused:
            marker["refused"] = True
            marker["note"] = REFUSED_KEPT_NOTE
        live_attributes = live.get("attributes") or {}
        marker["state"] = self.state is not None
        marker["attributes"] = sorted(self.attributes)
        marker["live"] = {
            "state": live.get("state"),
            "attributes": {k: live_attributes.get(k) for k in sorted(self.attributes)},
        }
        return marker

    def apply(self, data: dict[str, Any]) -> dict[str, Any]:
        """Put the overlay into one state (a dict with ``state`` and
        ``attributes``). The time keys of ``data`` that it has get the
        time of the would-be write. ``last_reported`` keeps a later live
        report, so it is never before ``last_updated``. Return ``data``."""
        live_state = data.get("state")
        live_attributes: dict[str, Any] = dict(data.get("attributes") or {})
        live = {"state": live_state, "attributes": live_attributes}
        if self.applied:
            if self.state is not None:
                data["state"] = self.state
                if "last_changed" in data and self.state != live_state:
                    data["last_changed"] = self.at.isoformat()
            if self.attributes:
                data["attributes"] = {**live_attributes, **self.attributes}
            if "last_updated" in data:
                data["last_updated"] = self.at.isoformat()
            if "last_reported" in data:
                data["last_reported"] = _later(data["last_reported"], self.at)
        data[MARKER] = self.marker(live)
        return data


def _later(value: Any, at: datetime) -> str:
    """The later of the time text ``value`` and ``at``, as ISO 8601 text.

    A would-be write is also a report. A live report after it stays.
    """
    if isinstance(value, str):
        try:
            live = datetime.fromisoformat(value)
            if live > at:
                return value
        except ValueError, TypeError:
            pass
    return at.isoformat()


@dataclass(frozen=True, slots=True)
class Overlay:
    """The overlay of one agent for some entities."""

    entries: Mapping[str, OverlayEntry] = field(default_factory=dict)

    def apply(self, entity_id: str, data: dict[str, Any]) -> dict[str, Any]:
        """Put the overlay of ``entity_id`` into ``data``, if it has one."""
        entry = self.entries.get(entity_id)
        return data if entry is None else entry.apply(data)


EMPTY = Overlay()


def _live(states: StateView, entity_id: str) -> _Value | None:
    state = states.get(entity_id)
    if state is None:
        return None
    return _Value(state.state, dict(state.attributes))


SWITCHING_DOMAINS = ("input_boolean", "switch", "light", "fan")
_GENERIC = "homeassistant"
_GENERIC_SERVICES = ("turn_on", "turn_off", "toggle")


def mapped_service(service: str, entity_id: str) -> str | None:
    """The key of ``SERVICE_EFFECTS`` for ``service`` on ``entity_id``, or
    ``None`` (unmapped).

    A service acts through the map on an entity of its own domain. The
    generic ``homeassistant.turn_on``, ``turn_off`` and ``toggle`` act as
    the service of the entity domain, for the switching domains.
    """
    domain, _, name = service.partition(".")
    entity_domain = entity_id.split(".", 1)[0]
    if domain == entity_domain:
        return service if service in SERVICE_EFFECTS else None
    if (
        domain == _GENERIC
        and name in _GENERIC_SERVICES
        and entity_domain in SWITCHING_DOMAINS
    ):
        return f"{entity_domain}.{name}"
    return None


def effect_of(service: str, entity_id: str) -> EffectFn | None:
    """The effect of ``service`` on ``entity_id``, or ``None`` (unmapped)."""
    key = mapped_service(service, entity_id)
    return None if key is None else SERVICE_EFFECTS.get(key)


def is_relative(service: str, entity_ids: Collection[str]) -> bool:
    """True if ``service`` sets a value from the current value of one of
    ``entity_ids`` (``RELATIVE_SERVICES``)."""
    return any(mapped_service(service, e) in RELATIVE_SERVICES for e in entity_ids)


def _view(entry: OverlayEntry | None, live: _Value) -> _Value:
    """The current value of an entity: the overlay entry on the live value."""
    if entry is None or not entry.applied:
        return live
    return _Value(
        entry.state if entry.state is not None else live.state,
        {**live.attributes, **entry.attributes},
    )


def _effect(write: WouldBeWrite, entity_id: str, now: _Value) -> Effect | None:
    """The effect of one write on one entity. A stored resolved effect wins
    over the service map."""
    if write.resolved is not None and entity_id in write.resolved:
        return write.resolved[entity_id]
    effect_fn = effect_of(write.service, entity_id) if write.complete else None
    return None if effect_fn is None else effect_fn(write.data, now)


def build(states: StateView, writes: Sequence[WouldBeWrite]) -> Overlay:
    """Fold the would-be writes, oldest first, onto the live states.

    An entity that the map does not cover for the service (another domain,
    a group, an unknown service) gets an entry with ``applied`` false, so
    that the read says that it shows the live value. An entity that HA does
    not know has no overlay.
    """
    entries: dict[str, OverlayEntry] = {}
    for write in writes:
        for entity_id in write.entities:
            live = _live(states, entity_id)
            if live is None:
                continue
            entry = entries.get(entity_id)
            effect = _effect(write, entity_id, _view(entry, live))
            if effect is not None and effect.refused and entry and entry.applied:
                # HA keeps the value that it had: the earlier overlay value.
                entry.at = write.at
                entry.service = write.service
                entry.refused = True
                continue
            if effect is None or effect.refused:
                entries[entity_id] = OverlayEntry(
                    entity_id,
                    write.at,
                    write.service,
                    applied=False,
                    note=REFUSED_NOTE if effect is not None else UNMAPPED_NOTE,
                )
                continue
            if entry is None or not entry.applied:
                entry = OverlayEntry(entity_id, write.at, write.service)
                entries[entity_id] = entry
            entry.at = write.at
            entry.service = write.service
            entry.refused = False
            if effect.state is not None:
                entry.state = effect.state
            entry.attributes.update(effect.attributes)
    return Overlay(entries)


def resolve(
    states: StateView, writes: Sequence[WouldBeWrite], write: WouldBeWrite
) -> dict[str, Effect | None]:
    """The effect of ``write`` on each of its entities, from the overlay of
    the earlier ``writes`` on the live states. The app stores the result
    with the row of a relative service. An entity that HA does not know
    gets no key, so that a later read resolves it then."""
    prior = build(states, writes)
    found: dict[str, Effect | None] = {}
    for entity_id in write.entities:
        live = _live(states, entity_id)
        if live is not None:
            found[entity_id] = _effect(
                write, entity_id, _view(prior.entries.get(entity_id), live)
            )
    return found


def resolved_value(effects: Mapping[str, Effect | None]) -> dict[str, Any]:
    """The JSON form of resolved effects, for the column ``value``."""
    return {
        RESOLVED_KEY: {
            k: (None if v is None else v.to_data()) for k, v in sorted(effects.items())
        }
    }


def resolved_of(value: Any) -> dict[str, Effect | None] | None:
    """The resolved effects of the column ``value``, or ``None``."""
    if not isinstance(value, Mapping):
        return None
    found = value.get(RESOLVED_KEY)
    if not isinstance(found, Mapping):
        return None
    return {k: Effect.from_data(v) for k, v in found.items() if isinstance(k, str)}


def latest_ids(data: Mapping[str, Any]) -> list[str]:
    """The entity IDs of the ``latest`` map of invocation data."""
    latest = data.get("latest")
    if not isinstance(latest, Mapping):
        return []
    return [
        k for k, v in latest.items() if isinstance(k, str) and isinstance(v, Mapping)
    ]


def apply_latest(data: dict[str, Any], overlay: Overlay) -> dict[str, Any]:
    """Put the overlay into the ``latest`` map of invocation data (the
    newest state of each entity of the merged changes). ``changes`` stays
    the record of the real HA events. Return ``data``."""
    latest = data.get("latest")
    if not overlay.entries or not isinstance(latest, Mapping):
        return data
    data["latest"] = {
        k: (overlay.apply(k, dict(v)) if isinstance(v, Mapping) else v)
        for k, v in latest.items()
    }
    return data


def applies(ctx: ToolContext) -> bool:
    """True if the reads of this call show the shadow overlay.

    Only a shadow call that is not a test (``dry_run``) does. The source
    also checks the current definition: a live agent has no shadow period,
    so its overlay is empty.
    """
    return ctx.shadow and not ctx.dry_run


async def overlay_for(
    ctx: ToolContext,
    source: OverlaySource | None,
    states: StateView,
    entity_ids: Collection[str],
    now: datetime,
) -> Overlay:
    """The overlay of the invocation agent for ``entity_ids``.

    The agent ID comes from the context, never from the arguments, so an
    agent never sees the overlay of another agent.
    """
    if source is None or not entity_ids or not applies(ctx):
        return EMPTY
    writes = await source.would_be_writes(ctx.agent.id, entity_ids, now)
    if not writes:
        return EMPTY
    return build(states, writes)
