"""The value of a climate input: a thermostat (TASK-272).

The value is an object with each field that the spec has. A field is ``null`` as
long as nobody set it. There are two groups:

- **settable fields**: a person or the agent sets them;
- **reported fields** (``current_temperature``, ``current_humidity`` and
  ``hvac_action``): only the agent sets them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from hagent_app.entities.fields import FieldError, flag, number, one_of, patch, whole

HVAC_MODES = ("off", "heat", "cool", "heat_cool", "auto", "dry", "fan_only")
HVAC_ACTIONS = (
    "cooling",
    "defrosting",
    "drying",
    "fan",
    "heating",
    "idle",
    "off",
    "preheating",
)
OFF = "off"
REPORTED = ("current_temperature", "current_humidity", "hvac_action")
# A bound that keeps a reported temperature short.
TEMP_LIMIT = 10_000.0
_RANGE = ("target_temperature_low", "target_temperature_high")
_TARGETS = ("target_temperature", *_RANGE, "target_humidity")
# The field of the value and the list of the spec.
_LISTS = {
    "preset_mode": "preset_modes",
    "fan_mode": "fan_modes",
    "swing_mode": "swing_modes",
    "swing_horizontal_mode": "swing_horizontal_modes",
}


class ClimateLike(Protocol):
    """The spec fields of a climate input."""

    @property
    def hvac_modes(self) -> Sequence[str]: ...
    @property
    def min_temp(self) -> float: ...
    @property
    def max_temp(self) -> float: ...
    @property
    def target(self) -> str: ...
    @property
    def target_humidity(self) -> bool | None: ...
    @property
    def min_humidity(self) -> int: ...
    @property
    def max_humidity(self) -> int: ...


def settable(spec: ClimateLike) -> list[str]:
    """The settable fields of the value."""
    return [
        "hvac_mode",
        *(["target_temperature"] if spec.target in {"single", "both"} else []),
        *(_RANGE if spec.target in {"range", "both"} else []),
        *(["target_humidity"] if spec.target_humidity else []),
        *(name for name, field in _LISTS.items() if getattr(spec, field)),
    ]


def _check(  # noqa: PLR0911 - one case for each field
    spec: ClimateLike, name: str, value: Any
) -> Any:
    if value is None and name in {*_TARGETS, *REPORTED}:
        return None
    match name:
        case "hvac_mode":
            return one_of(name, value, spec.hvac_modes)
        case "hvac_action":
            return one_of(name, value, HVAC_ACTIONS)
        case "current_temperature":
            return number(name, value, -TEMP_LIMIT, TEMP_LIMIT)
        case "current_humidity":
            return number(name, value, 0, 100)
        case "target_humidity":
            return whole(name, value, spec.min_humidity, spec.max_humidity)
        case (
            "target_temperature" | "target_temperature_low" | "target_temperature_high"
        ):
            return number(name, value, spec.min_temp, spec.max_temp)
        case _:
            return one_of(name, value, getattr(spec, _LISTS[name]))


def _power(
    spec: ClimateLike, current: Mapping[str, Any], memory: Mapping[str, Any], on: bool
) -> dict[str, Any]:
    """The mode for the actions on and off of HA."""
    others = [m for m in spec.hvac_modes if m != OFF]
    if OFF not in spec.hvac_modes or not others:
        msg = "this input cannot turn on or off: hvac_modes needs off and another mode"
        raise FieldError(msg)
    if not on:
        return {"hvac_mode": OFF}
    mode = current.get("hvac_mode")
    if mode in others:
        return {"hvac_mode": mode}
    return {"hvac_mode": memory.get("hvac_mode") or others[0]}


def apply(
    spec: ClimateLike,
    current: Mapping[str, Any],
    memory: Mapping[str, Any],
    change: Any,
    *,
    by_agent: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The new full value and the new memory (the last mode that is not off)."""
    names = settable(spec)
    if not by_agent and isinstance(change, dict) and "on" in change:
        if len(change) > 1:
            msg = "on stands alone in its patch"
            raise FieldError(msg)
        change = _power(spec, current, memory, flag("on", change["on"]))
    permitted = [*names, *REPORTED] if by_agent else names
    new = {k: _check(spec, k, v) for k, v in patch(change, permitted).items()}
    value = {k: current.get(k) for k in (*names, *REPORTED)} | new
    low, high = (value.get(k) for k in _RANGE)
    if low is not None and high is not None and low > high:
        msg = "target_temperature_low must not be more than target_temperature_high"
        raise FieldError(msg)
    mode = value["hvac_mode"]
    return value, {"hvac_mode": mode} if mode not in {None, OFF} else dict(memory)


def without_temperatures(current: Mapping[str, Any]) -> dict[str, Any]:
    """The value after a change of the unit: each temperature has another meaning."""
    return {
        k: v
        for k, v in current.items()
        if k not in {"current_temperature", "target_temperature", *_RANGE}
    }


def fit(spec: ClimateLike, current: Mapping[str, Any]) -> dict[str, Any]:
    """The value for a changed spec. Only a refused field gets lost."""
    value: dict[str, Any] = {}
    for name in (*settable(spec), *REPORTED):
        try:
            value[name] = _check(spec, name, current.get(name))
        except FieldError:
            value[name] = None
    return value


def fit_memory(spec: ClimateLike, memory: Mapping[str, Any]) -> dict[str, Any]:
    """The last mode that the changed spec still permits."""
    return dict(memory) if memory.get("hvac_mode") in spec.hvac_modes else {}


def widest(spec: ClimateLike) -> dict[str, Any]:
    """A value that is at least as long as each real one."""
    value: dict[str, Any] = {}
    for name in (*settable(spec), *REPORTED):
        if name in _LISTS:
            modes = getattr(spec, _LISTS[name])
            # ``null`` is longer than a mode of one letter.
            value[name] = max([None, *modes], key=lambda m: len(json.dumps(m)))
        else:
            # The longest JSON number has 24 characters.
            value[name] = "x" * 24
    return value
