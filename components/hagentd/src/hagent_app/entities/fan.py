"""The value of a fan (TASK-272).

The value is an object with ``on`` and with each field that the spec has. A field
is ``null`` as long as nobody set it. The rules of HA:

- The percentage 0 means off. A percentage above 0 or a preset means on.
- A preset clears the percentage, and a percentage clears the preset.
- ``on: true`` with no speed goes back to the last percentage or preset. With no
  last one, the speed stays unknown.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from hagent_app.entities.fields import FieldError, flag, one_of, patch, whole

DIRECTIONS = ("forward", "reverse")


class FanLike(Protocol):
    """The spec fields of a fan."""

    @property
    def speed_count(self) -> int | None: ...
    @property
    def preset_modes(self) -> Sequence[str] | None: ...
    @property
    def oscillate(self) -> bool | None: ...
    @property
    def direction(self) -> bool | None: ...


def fields(spec: FanLike) -> list[str]:
    """The fields of the value."""
    return [
        "on",
        *(["percentage"] if spec.speed_count else []),
        *(["preset_mode"] if spec.preset_modes else []),
        *(["oscillating"] if spec.oscillate else []),
        *(["direction"] if spec.direction else []),
    ]


def _check(spec: FanLike, name: str, value: Any) -> Any:
    match name:
        case "percentage":
            return whole(name, value, 0, 100)
        case "preset_mode":
            return one_of(name, value, spec.preset_modes or ())
        case "direction":
            return one_of(name, value, DIRECTIONS)
        case _:
            return flag(name, value)


def _speed(new: Mapping[str, Any]) -> bool | None:
    """What the speed of a patch says of ``on``. ``None``: it has no speed."""
    if "preset_mode" in new and "percentage" in new:
        msg = "a patch has a percentage or a preset_mode, not both"
        raise FieldError(msg)
    if "preset_mode" in new:
        return True
    return new["percentage"] > 0 if "percentage" in new else None


def apply(
    spec: FanLike, current: Mapping[str, Any], memory: Mapping[str, Any], change: Any
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The new full value and the new memory (the last speed)."""
    names = fields(spec)
    new = {k: _check(spec, k, v) for k, v in patch(change, names).items()}
    value = {k: current.get(k) for k in names}
    speed = _speed(new)
    on = new.get("on", speed)
    if speed is not None and on != speed:
        msg = "on does not agree with the percentage or the preset_mode"
        raise FieldError(msg)
    if on is not None and speed is None and on != value["on"]:
        # On goes back to the last speed. Off clears the speed.
        new |= dict(memory) if on else {}
        speed = on
    value |= new
    if speed is not None:
        value["on"] = on
        if "percentage" in value:
            value["percentage"] = new.get("percentage", None if on else 0)
        if "preset_mode" in value:
            value["preset_mode"] = new.get("preset_mode")
    last = {k: value[k] for k in ("percentage", "preset_mode") if value.get(k)}
    return value, last or dict(memory)


def fit(spec: FanLike, current: Mapping[str, Any]) -> dict[str, Any]:
    """The value for a changed spec. Only a refused field gets lost."""
    value: dict[str, Any] = {}
    for name in fields(spec):
        try:
            value[name] = _check(spec, name, current.get(name))
        except FieldError:
            value[name] = None
    return value


def fit_memory(spec: FanLike, memory: Mapping[str, Any]) -> dict[str, Any]:
    """The last speed that the changed spec still permits."""
    return {
        k: v
        for k, v in memory.items()
        if k in fields(spec) and fit(spec, memory).get(k) == v
    }


def widest(spec: FanLike) -> dict[str, Any]:
    """A value that is at least as long as each real one."""
    # ``null`` is longer than each percentage and than a preset of one letter.
    longest = max([None, *(spec.preset_modes or [])], key=lambda m: len(json.dumps(m)))
    wide: dict[str, Any] = {"on": False, "percentage": None, "oscillating": False}
    wide |= {"preset_mode": longest, "direction": "forward"}
    return {k: wide[k] for k in fields(spec)}
