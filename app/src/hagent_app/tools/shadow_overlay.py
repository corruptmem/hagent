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
read show the live HA value and say so (``applied`` false).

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
SHADOW_TOOL = "ha.call_service"


@dataclass(frozen=True, slots=True)
class WouldBeWrite:
    """One would-be service call of the shadow period, from one row."""

    at: datetime
    service: str
    entities: tuple[str, ...]
    data: Mapping[str, Any]
    # False when the row kept only the size of large arguments.
    complete: bool = True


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
    """What one service call sets: the state, attributes, or both."""

    state: str | None = None
    attributes: Mapping[str, Any] = field(default_factory=dict)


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


def _number_set(data: Mapping[str, Any], _now: _Value) -> Effect | None:
    # HA keeps the value of an input_number as a float.
    value = _number(data.get("value"))
    return None if value is None else Effect(state=str(value))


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


def _select_option(data: Mapping[str, Any], _now: _Value) -> Effect | None:
    option = data.get("option")
    return None if not isinstance(option, str) else Effect(state=option)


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
    attributes = {
        k: data[k] for k in _TEMPERATURE_KEYS if _number(data.get(k)) is not None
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


# ------------------------------------------------------------ the overlay


@dataclass(slots=True)
class OverlayEntry:
    """The overlay of one entity: the values that the would-be writes set.

    ``applied`` is false when the newest would-be write used a service that
    ``SERVICE_EFFECTS`` does not map. The read then shows the live value.
    """

    entity_id: str
    at: datetime
    service: str
    applied: bool = True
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
            marker["note"] = UNMAPPED_NOTE
            return marker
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
        time of the would-be write. Return ``data``."""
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
        data[MARKER] = self.marker(live)
        return data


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


def effect_of(service: str, entity_id: str) -> EffectFn | None:
    """The effect of ``service`` on ``entity_id``, or ``None`` (unmapped).

    A service acts through the map on an entity of its own domain. The
    generic ``homeassistant.turn_on``, ``turn_off`` and ``toggle`` act as
    the service of the entity domain, for the switching domains.
    """
    domain, _, name = service.partition(".")
    entity_domain = entity_id.split(".", 1)[0]
    if domain == entity_domain:
        return SERVICE_EFFECTS.get(service)
    if (
        domain == _GENERIC
        and name in _GENERIC_SERVICES
        and entity_domain in SWITCHING_DOMAINS
    ):
        return SERVICE_EFFECTS.get(f"{entity_domain}.{name}")
    return None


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
            effect_fn = effect_of(write.service, entity_id) if write.complete else None
            live = _live(states, entity_id)
            if live is None:
                continue
            entry = entries.get(entity_id)
            now = live
            if entry is not None and entry.applied:
                now = _Value(
                    entry.state if entry.state is not None else live.state,
                    {**live.attributes, **entry.attributes},
                )
            effect = None if effect_fn is None else effect_fn(write.data, now)
            if effect is None:
                entries[entity_id] = OverlayEntry(
                    entity_id, write.at, write.service, applied=False
                )
                continue
            if entry is None or not entry.applied:
                entry = OverlayEntry(entity_id, write.at, write.service)
                entries[entity_id] = entry
            entry.at = write.at
            entry.service = write.service
            if effect.state is not None:
                entry.state = effect.state
            entry.attributes.update(effect.attributes)
    return Overlay(entries)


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
