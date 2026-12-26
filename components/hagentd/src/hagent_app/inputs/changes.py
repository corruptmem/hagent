"""How a change makes the new value of an input (TASK-272).

``apply`` is the one way from a change to a new value. A change from HA and a
write of the agent both use it, under the lock of the agent. So two changes of
different fields cannot overwrite each other.

- A **simple input** (each kind but the ones below) takes its full value.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from hagent_app.inputs.spec import (
    InputSpec,
    InputValueError,
    check_value,
    initial_value,
)

SIMPLE_ROOM_BYTES = 1530
# Who changes the value: a person or an automation in HA, or the agent.
type Writer = Literal["ha", "agent"]


@dataclass(frozen=True, slots=True)
class Change:
    """The result of ``apply``: the full new value, whether it is new, and the
    fields that the inbox item gets next to ``value``."""

    value: Any
    changed: bool
    item: Mapping[str, Any] = field(default_factory=dict)


def apply(spec: InputSpec, current: Any, change: Any, writer: Writer) -> Change:
    """Apply ``change`` to the value ``current``. Raise ``InputValueError``."""
    value = check_value(spec, change)
    # A press of a button has no value and is always a change.
    return Change(value, value is None or bool(value != current))


def fit(spec: InputSpec, current: Any) -> tuple[Any, bool]:
    """The value for a changed spec, and true when the old value stays."""
    try:
        check_value(spec, current)
    except InputValueError:
        return initial_value(spec), False
    return current, True


def value_room(spec: InputSpec) -> int:
    """The most bytes of the value of the input as JSON in the link. A text of
    255 characters is at most 1530 bytes (``\\u`` escapes)."""
    del spec
    return SIMPLE_ROOM_BYTES


__all__ = ["Change", "Writer", "apply", "fit", "value_room"]
