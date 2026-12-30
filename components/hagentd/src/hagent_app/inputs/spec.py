"""The spec and the values of a managed input (TASK-83, TASK-271).

A **managed input** is an HA entity that a machine agent defines with the
``/inputs`` routes of its channel. The hagent integration creates it on the
device of the agent, or on a managed device of the agent (``device``). A
person, an automation or a dashboard changes it. The change becomes an item in
an inbox of the agent (``inbox``).

Kinds (the ``platform`` field):

- ``button``: no value. Each press makes an item.
- ``select``: one of ``options``.
- ``number``: a finite number from ``min`` to ``max``.
- ``text``: a text of ``min`` to ``max`` characters (at most 255, the HA
  limit), and with ``pattern`` a text that the pattern covers
  (``hagent_app.entities.pattern``). With ``mode`` ``password`` HA hides the text
  while a person types it. HA and the app still store it.
- ``switch``: true or false.
- ``date``, ``time``, ``datetime``: a date, a time of day, or both
  (``hagent_app.entities.times`` holds the forms).

The spec model is strict: unknown keys fail. The key, the platform and the
HA unique ID (``<agent ID>_input_<key>``) stay fixed for the life of the
input, so the entity ID stays the same across restarts.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    model_validator,
)

from hagent_app.common.inboxes import DEFAULT_INBOX, checked_inbox
from hagent_app.entities import climate, fan, light, times, units
from hagent_app.entities.climate import TEMP_LIMIT
from hagent_app.entities.fields import is_text
from hagent_app.entities.pattern import check_pattern, matches
from hagent_app.outputs.spec import (
    MAX_OPTIONS,
    MAX_OPTIONS_BYTES,
    SENSOR_DEVICE_CLASSES,
    TEXT_MAX_CHARS,
    TIME_DEVICE_CLASSES,
    Attribution,
    FanFields,
    Icon,
    Key,
    Modes,
    Option,
    OutputName,
    SafeText,
    Slug,
    Unit,
)

type InputPlatform = Literal[
    "button",
    "select",
    "number",
    "text",
    "switch",
    "date",
    "time",
    "datetime",
    "climate",
    "fan",
    "light",
    "todo",
]
INPUT_PLATFORMS: tuple[InputPlatform, ...] = (
    "button",
    "select",
    "number",
    "text",
    "switch",
    "date",
    "time",
    "datetime",
    "climate",
    "fan",
    "light",
    "todo",
)
# The largest absolute bound of a number input. HA shows the state as text,
# so a bound keeps each value short.
NUMBER_LIMIT = 1e15
Temperature = Annotated[
    float, Field(ge=-TEMP_LIMIT, le=TEMP_LIMIT, allow_inf_nan=False)
]
TodoFeature = Literal[
    "create", "update", "delete", "move", "due_date", "due_datetime", "description"
]
HvacMode = Literal["off", "heat", "cool", "heat_cool", "auto", "dry", "fan_only"]
# HA has the same classes for a number as for a sensor with a number.
NUMBER_DEVICE_CLASSES = SENSOR_DEVICE_CLASSES - TIME_DEVICE_CLASSES - {"enum"}


class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    key: Key
    name: OutputName
    icon: Icon | None = None
    # The key of a managed device of the agent. None: the device of the agent.
    device: Key | None = None
    # The inbox that gets the item of each change.
    inbox: Annotated[str, AfterValidator(checked_inbox)] = DEFAULT_INBOX
    # The options of TASK-272. An option that the agent does not set stays out of
    # the stored form, so that an older spec stays the same spec.
    entity_category: Literal["config", "diagnostic"] | None = None
    # HA reads these two only when it first registers the entity.
    enabled_default: bool | None = None
    visible_default: bool | None = None
    attribution: Attribution | None = None
    assumed_state: bool | None = None

    def to_data(self) -> dict[str, Any]:
        """The JSON form that the store keeps."""
        return self.model_dump(mode="json", exclude_none=True)


class ButtonSpec(_Spec):
    """A button. It has no value: each press makes an item."""

    platform: Literal["button"]
    device_class: Literal["identify", "restart", "update"] | None = None


class SelectSpec(_Spec):
    """A select: the value is one of ``options``."""

    platform: Literal["select"]
    options: Annotated[list[Option], Field(min_length=1, max_length=MAX_OPTIONS)]
    initial: Option | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if len(set(self.options)) != len(self.options):
            msg = "options must be unique"
            raise ValueError(msg)
        if sum(len(o.encode()) for o in self.options) > MAX_OPTIONS_BYTES:
            msg = f"the options have at most {MAX_OPTIONS_BYTES} bytes in total"
            raise ValueError(msg)
        if self.initial is not None and self.initial not in self.options:
            msg = "initial must be one of the options"
            raise ValueError(msg)
        return self


def _finite(value: float, name: str) -> None:
    if not math.isfinite(value) or abs(value) > NUMBER_LIMIT:
        msg = f"{name} must be a finite number of at most {NUMBER_LIMIT:g}"
        raise ValueError(msg)


class NumberSpec(_Spec):
    """A number from ``min`` to ``max``. ``step`` sets the HA input step.
    ``mode`` is the HA display mode: ``auto``, ``box`` or ``slider``."""

    platform: Literal["number"]
    min: float
    max: float
    step: Annotated[float, Field(gt=0)] = 1.0
    unit: Unit | None = None
    mode: Literal["auto", "box", "slider"] = "auto"
    device_class: Slug | None = None
    initial: float | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        for name in ("min", "max", "step"):
            _finite(getattr(self, name), name)
        if self.min >= self.max:
            msg = "min must be less than max"
            raise ValueError(msg)
        if self.device_class is not None:
            if self.device_class not in NUMBER_DEVICE_CLASSES:
                msg = f"device_class {self.device_class} is not an HA number class"
                raise ValueError(msg)
            if not units.fits(self.device_class, self.unit):
                msg = (
                    f"the unit {self.unit or 'none'} does not go with the "
                    f"device_class {self.device_class}"
                )
                raise ValueError(msg)
        if self.initial is not None and not self.min <= self.initial <= self.max:
            msg = "initial must be from min to max"
            raise ValueError(msg)
        return self


class TextSpec(_Spec):
    """A text of ``min`` to ``max`` characters."""

    platform: Literal["text"]
    min: Annotated[int, Field(ge=0, le=TEXT_MAX_CHARS)] = 0
    max: Annotated[int, Field(ge=1, le=TEXT_MAX_CHARS)] = 100
    # The agent sets ``initial``, and HA shows it as the state: it must
    # hold no control or format character.
    initial: Annotated[str, SafeText] | None = None
    mode: Literal["text", "password"] | None = None
    pattern: Annotated[str, SafeText, AfterValidator(check_pattern)] | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.min > self.max:
            msg = "min must not be more than max"
            raise ValueError(msg)
        if self.initial is not None and not self.min <= len(self.initial) <= self.max:
            msg = "initial must have from min to max characters"
            raise ValueError(msg)
        if self.initial is not None and self.mode == "password":
            msg = "a password has no initial: the spec is not secret"
            raise ValueError(msg)
        if (
            self.initial is not None
            and self.pattern is not None
            and not matches(self.pattern, self.initial)
        ):
            msg = "the pattern does not cover initial"
            raise ValueError(msg)
        return self


class SwitchSpec(_Spec):
    """A switch: true (on) or false (off)."""

    platform: Literal["switch"]
    device_class: Literal["outlet", "switch"] | None = None
    initial: bool | None = None


def _initial(parsed: str | None, form: str) -> str:
    if parsed is None:
        msg = f"initial must be {form}"
        raise ValueError(msg)
    return parsed


class DateSpec(_Spec):
    """A date."""

    platform: Literal["date"]
    initial: (
        Annotated[
            str,
            AfterValidator(lambda v: _initial(times.parse_date(v), times.DATE_FORM)),
        ]
        | None
    ) = None


class TimeSpec(_Spec):
    """A time of day."""

    platform: Literal["time"]
    initial: (
        Annotated[
            str,
            AfterValidator(lambda v: _initial(times.parse_time(v), times.TIME_FORM)),
        ]
        | None
    ) = None


class DateTimeSpec(_Spec):
    """A date with a time. The app stores it in UTC."""

    platform: Literal["datetime"]
    initial: (
        Annotated[
            str,
            AfterValidator(
                lambda v: _initial(times.parse_moment(v), times.MOMENT_FORM)
            ),
        ]
        | None
    ) = None


class FanSpec(_Spec, FanFields):
    """A fan (``hagent_app.entities.fan``)."""

    platform: Literal["fan"]


ColorModeName = Literal[
    "onoff",
    "brightness",
    "color_temp",
    "hs",
    "xy",
    "rgb",
    "rgbw",
    "rgbww",
    "white",
]
Kelvin = Annotated[int, Field(ge=light.KELVIN_LIMITS[0], le=light.KELVIN_LIMITS[1])]


class LightSpec(_Spec):
    """A light (``hagent_app.entities.light``)."""

    platform: Literal["light"]
    color_modes: Annotated[list[ColorModeName], Field(min_length=1, max_length=7)] = [
        "onoff"
    ]
    min_color_temp_kelvin: Kelvin | None = None
    max_color_temp_kelvin: Kelvin | None = None
    effects: Modes | None = None
    # A person can give a transition time or a flash with a change.
    transition: bool | None = None
    flash: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _range(cls, data: Any) -> Any:
        """The stored spec of a light with a colour temperature always has its range,
        so the integration and the app use the same one."""
        if not isinstance(data, dict):
            return data
        modes = data.get("color_modes")
        if not isinstance(modes, list) or not any(
            m in modes for m in light.KELVIN_MODES
        ):
            return data
        low, high = light.DEFAULT_KELVIN
        return {"min_color_temp_kelvin": low, "max_color_temp_kelvin": high, **data}

    @model_validator(mode="after")
    def _check(self) -> Self:
        light.check_modes(self.color_modes)
        low, high = self.min_color_temp_kelvin, self.max_color_temp_kelvin
        if light.KELVIN_MODES.isdisjoint(self.color_modes):
            if low is not None or high is not None:
                msg = (
                    "min_color_temp_kelvin and max_color_temp_kelvin need the color "
                    "mode color_temp or rgbww"
                )
                raise ValueError(msg)
        elif low is None or high is None or low >= high:
            msg = "min_color_temp_kelvin must be less than max_color_temp_kelvin"
            raise ValueError(msg)
        return self


# The limits of HA for a thermostat with none, in each unit.
_TEMP_LIMITS = {"°C": (7.0, 35.0), "°F": (45.0, 95.0)}


def _precision(value: float) -> float:
    if value not in {0.1, 0.5, 1.0}:
        msg = "precision is 0.1, 0.5 or 1"
        raise ValueError(msg)
    return value


class ClimateSpec(_Spec):
    """A thermostat (``hagent_app.entities.climate``). ``target`` says which target
    temperatures a person can set: one, a range, both or none."""

    platform: Literal["climate"]
    hvac_modes: Annotated[list[HvacMode], Field(min_length=1, max_length=7)]
    unit: Literal["°C", "°F"] = "°C"
    target: Literal["single", "range", "both", "none"] = "single"
    min_temp: Temperature = 0
    max_temp: Temperature = 0
    target_temp_step: Annotated[float, Field(gt=0, le=100)] | None = None
    precision: Annotated[float, AfterValidator(_precision)] | None = None
    target_humidity: bool | None = None
    min_humidity: Annotated[int, Field(ge=0, le=100)] = 30
    max_humidity: Annotated[int, Field(ge=0, le=100)] = 99
    target_humidity_step: Annotated[int, Field(ge=1, le=100)] | None = None
    preset_modes: Modes | None = None
    fan_modes: Modes | None = None
    swing_modes: Modes | None = None
    swing_horizontal_modes: Modes | None = None

    @model_validator(mode="before")
    @classmethod
    def _limits(cls, data: Any) -> Any:
        """The stored spec always has its limits, so the integration and the app
        use the same ones."""
        if not isinstance(data, dict):
            return data
        unit = data.get("unit", "°C")
        low, high = _TEMP_LIMITS.get(unit if isinstance(unit, str) else "", (0.0, 0.0))
        return {"min_temp": low, "max_temp": high, **data}

    @model_validator(mode="after")
    def _check(self) -> Self:
        if len(set(self.hvac_modes)) != len(self.hvac_modes):
            msg = "hvac_modes must be unique"
            raise ValueError(msg)
        if self.min_temp >= self.max_temp:
            msg = "min_temp must be less than max_temp"
            raise ValueError(msg)
        if self.min_humidity >= self.max_humidity:
            msg = "min_humidity must be less than max_humidity"
            raise ValueError(msg)
        return self


_ALL_FEATURES: list[TodoFeature] = [
    "create",
    "update",
    "delete",
    "move",
    "due_date",
    "due_datetime",
    "description",
]


class TodoSpec(_Spec):
    """A to-do list (``hagent_app.entities.todo``). ``features`` says what a person
    can do. The agent can do everything."""

    platform: Literal["todo"]
    features: Annotated[list[TodoFeature], Field(max_length=7)] = _ALL_FEATURES

    @model_validator(mode="after")
    def _check(self) -> Self:
        if len(set(self.features)) != len(self.features):
            msg = "features must be unique"
            raise ValueError(msg)
        return self


type InputSpec = Annotated[
    ButtonSpec
    | SelectSpec
    | NumberSpec
    | TextSpec
    | SwitchSpec
    | DateSpec
    | TimeSpec
    | DateTimeSpec
    | ClimateSpec
    | FanSpec
    | LightSpec
    | TodoSpec,
    Field(discriminator="platform"),
]
_ADAPTER: TypeAdapter[InputSpec] = TypeAdapter(InputSpec)


def parse_spec(data: Any) -> InputSpec:
    """Validate a spec. Raise ``ValidationError``."""
    return _ADAPTER.validate_python(data)


class InputValueError(ValueError):
    """A value does not fit its input."""


def check_value(  # noqa: PLR0911, PLR0912 - one case for each kind
    spec: InputSpec, value: Any
) -> Any:
    """Return ``value`` in its stored form. Raise ``InputValueError``.

    A button takes ``None`` only. Each other kind refuses ``None``: a
    person always sets a value.
    """
    match spec:
        case ButtonSpec():
            if value is not None:
                msg = f"{spec.key}: a button has no value"
                raise InputValueError(msg)
            return None
        case SwitchSpec():
            if not isinstance(value, bool):
                msg = f"{spec.key}: a switch takes true or false"
                raise InputValueError(msg)
            return value
        case SelectSpec():
            if not isinstance(value, str) or value not in spec.options:
                msg = f"{spec.key}: the value must be one of the options"
                raise InputValueError(msg)
            return value
        case NumberSpec():
            if isinstance(value, bool) or not isinstance(value, int | float):
                msg = f"{spec.key}: this input takes a number"
                raise InputValueError(msg)
            try:
                number = float(value)
            except OverflowError:
                msg = f"{spec.key}: the number is too large"
                raise InputValueError(msg) from None
            if not math.isfinite(number) or not spec.min <= number <= spec.max:
                msg = (
                    f"{spec.key}: the number must be from {spec.min:g} to {spec.max:g}"
                )
                raise InputValueError(msg)
            return int(number) if number.is_integer() else number
        case TextSpec():
            if (
                not isinstance(value, str)
                or not spec.min <= len(value) <= spec.max
                or not is_text(value)
            ):
                msg = (
                    f"{spec.key}: the text must have from {spec.min} to "
                    f"{spec.max} characters"
                )
                raise InputValueError(msg)
            if spec.pattern is not None and not matches(spec.pattern, value):
                msg = f"{spec.key}: the pattern {spec.pattern} must cover the text"
                raise InputValueError(msg)
            return value
        case DateSpec():
            return _time_value(spec.key, times.parse_date(value), times.DATE_FORM)
        case TimeSpec():
            return _time_value(spec.key, times.parse_time(value), times.TIME_FORM)
        case DateTimeSpec():
            return _time_value(spec.key, times.parse_moment(value), times.MOMENT_FORM)
        case ClimateSpec() | FanSpec() | LightSpec() | TodoSpec():
            msg = f"{spec.key}: this input has no simple value"  # ``changes.apply``
            raise InputValueError(msg)


def _time_value(key: str, parsed: str | None, form: str) -> str:
    if parsed is None:
        msg = f"{key}: this input takes {form}"
        raise InputValueError(msg)
    return parsed


def initial_value(spec: InputSpec) -> Any:
    """The value of an input before the first change: ``initial``, else
    ``None`` (HA shows ``unknown``). An object has each field with ``None``."""
    if isinstance(spec, ClimateSpec):
        return climate.fit(spec, {})
    if isinstance(spec, FanSpec):
        return fan.fit(spec, {})
    if isinstance(spec, LightSpec):
        return light.fit(spec, {})
    if isinstance(spec, TodoSpec):
        return []
    initial = getattr(spec, "initial", None)
    return None if initial is None else check_value(spec, initial)


__all__ = [
    "INPUT_PLATFORMS",
    "ButtonSpec",
    "ClimateSpec",
    "DateSpec",
    "DateTimeSpec",
    "FanSpec",
    "InputPlatform",
    "InputSpec",
    "InputValueError",
    "LightSpec",
    "NumberSpec",
    "SelectSpec",
    "SwitchSpec",
    "TextSpec",
    "TimeSpec",
    "TodoSpec",
    "check_value",
    "initial_value",
    "parse_spec",
]
