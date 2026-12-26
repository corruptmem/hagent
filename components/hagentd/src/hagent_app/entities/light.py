"""The value of a light input (TASK-275).

The value is an object with ``on`` and with each field that the spec has. A field is
``null`` as long as nobody set it. The rules:

- The brightness 0 means off.
- A brightness above 0, a colour or an effect means on, when the patch has no ``on``.
- **Off changes only** ``on``. The brightness, the colour and the effect stay in the
  value, so ``on: true`` alone brings them back. A patch with ``on: false`` can also
  set them for the next time.
- The light has one colour. A colour field sets ``color_mode`` and clears the other
  colour fields. ``color_mode`` ``white`` has no field: its value is the brightness.
- A change of the colour keeps the effect, and ``effect: null`` ends it.

``transition`` and ``flash`` are no state. They tell the agent how to make one change
(``action``), so no value holds them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from hagent_app.entities.fields import FieldError, flag, number, one_of, patch, whole

COLOR_MODES = (
    "onoff",
    "brightness",
    "color_temp",
    "hs",
    "xy",
    "rgb",
    "rgbw",
    "rgbww",
    "white",
)
# These two stand alone in a spec, and a light with one of them has no colour.
PLAIN_MODES = ("onoff", "brightness")
# The field of each colour mode that has one.
COLOR_FIELDS = {
    "color_temp": "color_temp_kelvin",
    "hs": "hs_color",
    "xy": "xy_color",
    "rgb": "rgb_color",
    "rgbw": "rgbw_color",
    "rgbww": "rgbww_color",
}
_MODE_OF = {name: mode for mode, name in COLOR_FIELDS.items()}
_FULL_COLORS = frozenset({"hs", "xy", "rgb", "rgbw", "rgbww"})
# HA converts a colour for these modes with the range of the colour temperature.
KELVIN_MODES = frozenset({"color_temp", "rgbww"})
# The range of HA for a light that names none, and the bounds of a range.
DEFAULT_KELVIN = (2000, 6535)
KELVIN_LIMITS = (1000, 40_000)
FLASHES = ("short", "long")
# The longest transition that HA takes, in seconds.
MAX_TRANSITION = 6553
# How many decimals HA shows of a colour.
_HS_DECIMALS = 3
_XY_DECIMALS = 6


class LightLike(Protocol):
    """The spec fields of a light."""

    @property
    def color_modes(self) -> Sequence[str]: ...
    @property
    def min_color_temp_kelvin(self) -> int | None: ...
    @property
    def max_color_temp_kelvin(self) -> int | None: ...
    @property
    def effects(self) -> Sequence[str] | None: ...
    @property
    def transition(self) -> bool | None: ...
    @property
    def flash(self) -> bool | None: ...


def check_modes(modes: Sequence[str]) -> None:
    """Raise ``ValueError`` for a set of colour modes that HA refuses."""
    if len(set(modes)) != len(modes):
        msg = "color_modes must be unique"
        raise ValueError(msg)
    for mode in PLAIN_MODES:
        if mode in modes and len(modes) > 1:
            msg = f"the color mode {mode} stands alone"
            raise ValueError(msg)
    if "white" in modes and _FULL_COLORS.isdisjoint(modes):
        msg = "the color mode white needs one of hs, xy, rgb, rgbw or rgbww"
        raise ValueError(msg)


def _colors(spec: LightLike) -> list[str]:
    return [COLOR_FIELDS[m] for m in spec.color_modes if m in COLOR_FIELDS]


def fields(spec: LightLike) -> list[str]:
    """The fields of the value."""
    colors = _colors(spec)
    return [
        "on",
        *([] if "onoff" in spec.color_modes else ["brightness"]),
        *(["color_mode", *colors] if colors else []),
        *(["effect"] if spec.effects else []),
    ]


def _parts(
    name: str, value: Any, highest: Sequence[float], decimals: int
) -> list[float | int]:
    """A colour as a list of numbers from 0 to ``highest``."""
    if not isinstance(value, list) or len(value) != len(highest):
        msg = f"{name} must be a list of {len(highest)} numbers"
        raise FieldError(msg)
    found = [number(name, v, 0, top) for v, top in zip(value, highest, strict=True)]
    # HA converts between the colour forms, and each one adds decimals.
    rounded = [round(float(v), decimals) for v in found]
    return [int(v) if v.is_integer() else v for v in rounded]


def _check(  # noqa: PLR0911 - one case for each field
    spec: LightLike, name: str, value: Any
) -> Any:
    if value is None and name != "on":
        return None
    match name:
        case "brightness":
            return whole(name, value, 0, 255)
        case "color_mode":
            return one_of(name, value, spec.color_modes)
        case "color_temp_kelvin":
            low, high = DEFAULT_KELVIN
            low = spec.min_color_temp_kelvin or low
            return whole(name, value, low, spec.max_color_temp_kelvin or high)
        case "hs_color":
            return _parts(name, value, (360, 100), _HS_DECIMALS)
        case "xy_color":
            return _parts(name, value, (1, 1), _XY_DECIMALS)
        case "rgb_color" | "rgbw_color" | "rgbww_color":
            size = len(name.removesuffix("_color"))
            if isinstance(value, list) and len(value) == size:
                return [whole(name, v, 0, 255) for v in value]
            msg = f"{name} must be a list of {size} whole numbers"
            raise FieldError(msg)
        case "effect":
            return one_of(name, value, spec.effects or ())
        case _:
            return flag(name, value)


def _color(new: Mapping[str, Any], names: Sequence[str]) -> dict[str, Any]:
    """The colour part of the value after the patch ``new``, or nothing when the
    patch has no colour."""
    given = [n for n in names if new.get(n) is not None]
    if len(given) > 1:
        msg = f"a patch has one colour, not {' and '.join(given)}"
        raise FieldError(msg)
    mode = new.get("color_mode")
    if given:
        if "color_mode" in new and mode != _MODE_OF[given[0]]:
            msg = f"color_mode does not agree with {given[0]}"
            raise FieldError(msg)
        mode = _MODE_OF[given[0]]
    elif "color_mode" not in new:
        return {}
    return {"color_mode": mode} | {n: new.get(n) for n in names}


def _split(spec: LightLike, change: Any) -> tuple[Any, dict[str, Any]]:
    """The patch of the value, and the action."""
    if not isinstance(change, dict):
        return change, {}
    action: dict[str, Any] = {}
    if spec.transition and "transition" in change:
        action["transition"] = number(
            "transition", change["transition"], 0, MAX_TRANSITION
        )
    if spec.flash and "flash" in change:
        action["flash"] = one_of("flash", change["flash"], FLASHES)
    return {k: v for k, v in change.items() if k not in action}, action


def apply(
    spec: LightLike, current: Mapping[str, Any], change: Any, *, by_agent: bool
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The new full value, and the action: how to make the change."""
    names, colors = fields(spec), _colors(spec)
    action: dict[str, Any] = {}
    if by_agent:
        if isinstance(change, dict) and not {"transition", "flash"}.isdisjoint(change):
            msg = "transition and flash are no state: only a change from HA has them"
            raise FieldError(msg)
    else:
        change, action = _split(spec, change)
    new = {k: _check(spec, k, v) for k, v in patch(change, names).items()}
    value = {k: current.get(k) for k in names}
    if new.get("brightness") == 0:
        if new.get("on"):
            msg = "on does not agree with the brightness 0"
            raise FieldError(msg)
        # The light keeps its last brightness for the next time.
        del new["brightness"]
        new["on"] = False
    color = _color(new, colors)
    if color and new.get("color_mode") == value.get("color_mode"):
        # The same mode with no colour field keeps the colour.
        color |= {n: value[n] for n in colors if n not in new}
    if any(v is not None for v in new.values()):
        new.setdefault("on", True)
    return value | new | color, action


def fit(spec: LightLike, current: Mapping[str, Any]) -> dict[str, Any]:
    """The value for a changed spec. Only a refused field gets lost. A colour
    temperature moves to the nearest limit: HA does not restore a light with a color
    mode and no colour from a scene."""
    value: dict[str, Any] = {}
    current = dict(current)
    kelvin = current.get("color_temp_kelvin")
    low, high = spec.min_color_temp_kelvin, spec.max_color_temp_kelvin
    if kelvin is not None and low is not None and high is not None:
        current["color_temp_kelvin"] = max(low, min(high, kelvin))
    for name in fields(spec):
        try:
            value[name] = _check(spec, name, current.get(name))
        except FieldError:
            value[name] = None
    return value


def widest(spec: LightLike) -> dict[str, Any]:
    """A value that is at least as long as each real one."""
    # ``null`` is longer than each brightness and than an effect of one letter.
    longest = max([None, *(spec.effects or [])], key=lambda m: len(json.dumps(m)))
    # The longest number of a colour has 8 characters.
    wide: dict[str, Any] = {
        "on": False,
        "brightness": None,
        "color_mode": "brightness",
        "color_temp_kelvin": KELVIN_LIMITS[1],
        "effect": longest,
    }
    wide |= {n: ["x" * 8] * 5 for n in COLOR_FIELDS.values() if n not in wide}
    return {k: wide[k] for k in fields(spec)}
