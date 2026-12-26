"""How a change makes the new value of an input (TASK-272).

``apply`` is the one way from a change to a new value. A change from HA and a
write of the agent both use it, under the lock of the agent. So two changes of
different fields cannot overwrite each other.

- A **simple input** (each kind but the ones below) takes its full value.
- A **climate** or **fan** input takes a **patch**: an object with the fields to
  change. The inbox item gets ``changes`` with the fields that changed.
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

from hagent_app.entities import climate, fan, todo
from hagent_app.entities.fields import FieldError
from hagent_app.inputs.spec import (
    ClimateSpec,
    FanSpec,
    InputSpec,
    InputValueError,
    TodoSpec,
    check_value,
    initial_value,
)

SIMPLE_ROOM_BYTES = 1530
# Who changes the value: a person or an automation in HA, or the agent.
type Writer = Literal["ha", "agent"]


@dataclass(frozen=True, slots=True)
class Change:
    """The result of ``apply``: the full new value, whether it is new, the fields
    that the inbox item gets next to ``value``, and the new memory."""

    value: Any
    changed: bool
    item: Mapping[str, Any] = field(default_factory=dict)
    memory: Mapping[str, Any] = field(default_factory=dict)


def apply(
    spec: InputSpec,
    current: Any,
    memory: Mapping[str, Any],
    change: Any,
    writer: Writer,
) -> Change:
    """Apply ``change`` to the value ``current``. Raise ``InputValueError``."""
    if isinstance(spec, ClimateSpec | FanSpec):
        old = current or {}
        try:
            if isinstance(spec, FanSpec):
                new, kept = fan.apply(spec, old, memory, change)
            else:
                by_agent = writer == "agent"
                new, kept = climate.apply(spec, old, memory, change, by_agent=by_agent)
        except FieldError as err:
            msg = f"{spec.key}: {err}"
            raise InputValueError(msg) from None
        changes = {k: v for k, v in new.items() if v != old.get(k)}
        return Change(new, bool(changes), {"changes": changes}, kept)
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
    if isinstance(spec, ClimateSpec):
        current = current or {}
        if isinstance(old, ClimateSpec) and old.unit != spec.unit:
            current = climate.without_temperatures(current)
        value = climate.fit(spec, current)
        return Fitted(value, True, climate.fit_memory(spec, memory))
    try:
        check_value(spec, current)
    except InputValueError:
        return Fitted(initial_value(spec), False)
    return Fitted(current, True)


def value_room(spec: InputSpec) -> int:
    """The most bytes of the value of the input as JSON in the link. A text of
    255 characters is at most 1530 bytes (``\\u`` escapes)."""
    if isinstance(spec, FanSpec):
        return len(json.dumps(fan.widest(spec)))
    if isinstance(spec, ClimateSpec):
        return len(json.dumps(climate.widest(spec)))
    if isinstance(spec, TodoSpec):
        return todo.MAX_BYTES
    return SIMPLE_ROOM_BYTES


__all__ = ["Change", "Fitted", "Writer", "apply", "fit", "value_room"]
