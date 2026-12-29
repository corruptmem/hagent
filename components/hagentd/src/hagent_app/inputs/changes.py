"""How a change makes the new value of an input (TASK-272).

``apply`` is the one way from a change to a new value. A change from HA and a
write of the agent both use it, under the lock of the agent. So two changes of
different fields cannot overwrite each other.

- A **simple input** (each kind but the ones below) takes its full value.
- A **climate**, **fan** or **light** input takes a **patch**: an object with the
  fields to change. The inbox item gets ``changes`` with the fields that changed. The
  item of a light also gets ``action``: the transition and the flash, which are no
  state.
- A **todo** input takes an **operation** (``hagent_app.entities.todo``). The inbox
  item gets the operation with its to-do item, never the full list.

The **memory** of an input is what the app must remember but HA does not show: the
last mode that was not off, or the last speed.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from hagent_app.entities import climate, fan, light, todo, units
from hagent_app.entities.fields import FieldError
from hagent_app.inputs.spec import (
    ClimateSpec,
    FanSpec,
    InputSpec,
    InputValueError,
    LightSpec,
    NumberSpec,
    TodoSpec,
    check_value,
    initial_value,
)

SIMPLE_ROOM_BYTES = 1530
# Who changes the value: a person or an automation in HA, or the agent.
type Writer = Literal["ha", "agent"]


@dataclass(frozen=True, slots=True)
class Change:
    """The result of ``apply``: the full new value, whether the agent gets an item,
    the fields that the item gets next to ``value``, and the new memory. ``stored``
    is false for a flash that changes no value."""

    value: Any
    changed: bool
    item: Mapping[str, Any] = field(default_factory=dict)
    memory: Mapping[str, Any] = field(default_factory=dict)
    stored: bool = True


def apply(
    spec: InputSpec,
    current: Any,
    memory: Mapping[str, Any],
    change: Any,
    writer: Writer,
) -> Change:
    """Apply ``change`` to the value ``current``. Raise ``InputValueError``."""
    if isinstance(spec, ClimateSpec | FanSpec | LightSpec):
        old = current or {}
        by_agent = writer == "agent"
        action: Mapping[str, Any] = {}
        kept: Mapping[str, Any] = {}
        try:
            if isinstance(spec, FanSpec):
                new, kept = fan.apply(spec, old, memory, change)
            elif isinstance(spec, LightSpec):
                new, action = light.apply(spec, old, change, by_agent=by_agent)
            else:
                new, kept = climate.apply(spec, old, memory, change, by_agent=by_agent)
        except FieldError as err:
            msg = f"{spec.key}: {err}"
            raise InputValueError(msg) from None
        changes = {k: v for k, v in new.items() if v != old.get(k)}
        item = {"changes": changes} | ({"action": action} if action else {})
        # A flash is an event, so it reaches the agent also with no new value.
        changed = bool(changes) or "flash" in action
        return Change(new, changed, item, kept, stored=bool(changes))
    if isinstance(spec, TodoSpec):
        items = current or []
        features = spec.features if writer == "ha" else None
        try:
            done = todo.apply(items, change, features)
        except FieldError as err:
            msg = f"{spec.key}: {err}"
            raise InputValueError(msg) from None
        return Change(done.items, done.items != items, done.item)
    value = check_value(spec, change)
    # A press of a button has no value and is always a change.
    return Change(value, value is None or bool(value != current))


@dataclass(frozen=True, slots=True)
class Fitted:
    """The value of an input after a change of its spec. ``kept``: it is still the
    value that somebody set."""

    value: Any
    kept: bool
    memory: Mapping[str, Any] = field(default_factory=dict)


def fit(
    spec: InputSpec, old: InputSpec, current: Any, memory: Mapping[str, Any]
) -> Fitted:
    """The value for the spec ``spec`` that replaces ``old``."""
    if isinstance(spec, TodoSpec):
        # A new spec never removes an item.
        return Fitted(current or [], True)
    if isinstance(spec, FanSpec):
        value = fan.fit(spec, current or {})
        return Fitted(value, True, fan.fit_memory(spec, memory))
    if isinstance(spec, LightSpec):
        return Fitted(light.fit(spec, current or {}), True)
    if isinstance(spec, ClimateSpec):
        current = current or {}
        if isinstance(old, ClimateSpec) and old.unit != spec.unit:
            current = climate.without_temperatures(current)
        value = climate.fit(spec, current)
        return Fitted(value, True, climate.fit_memory(spec, memory))
    # The number that somebody set is in the old unit (TASK-279).
    stale = (
        isinstance(spec, NumberSpec)
        and isinstance(old, NumberSpec)
        and units.canonical(old.unit) != units.canonical(spec.unit)
    )
    try:
        check_value(spec, current)
    except InputValueError:
        stale = True
    if stale:
        return Fitted(initial_value(spec), False)
    return Fitted(current, True)


def value_room(spec: InputSpec) -> int:
    """The most bytes of the value of the input as JSON in the link. A text of
    255 characters is at most 1530 bytes (``\\u`` escapes)."""
    if isinstance(spec, FanSpec):
        return len(json.dumps(fan.widest(spec)))
    if isinstance(spec, LightSpec):
        return len(json.dumps(light.widest(spec)))
    if isinstance(spec, ClimateSpec):
        return len(json.dumps(climate.widest(spec)))
    if isinstance(spec, TodoSpec):
        return todo.MAX_BYTES
    return SIMPLE_ROOM_BYTES


__all__ = ["Change", "Fitted", "Writer", "apply", "fit", "value_room"]
