"""The spec and the values of a managed output (task-64, ADR 2026-11-26).

A **managed output** is an HA entity that an agent defines with the
``self`` tools. The hagent integration creates it under the device of the
agent. The agent sets its value with ``output.set`` or with a rule write.

The spec model is strict: unknown keys fail. A later field is optional, and
the store keeps the spec as JSON, so a new field needs no migration.

Kinds of value:

- ``binary_sensor``: true or false.
- An **enum sensor** (``options`` set): one of the options.
- A **numeric sensor** (a ``unit``, a ``state_class`` or a numeric
  ``device_class``): a finite number.
- A **text sensor** (none of the above): a text of at most 255 characters.

Each kind also takes ``null``: HA then shows the state ``unknown``.

**Output attributes** (TASK-152): a value write can carry an object of
attributes. Each attribute value is a JSON value (TASK-253). HA shows them
as the state attributes of the entity. The attributes are part of the
value: a write without attributes clears them. ``check_attributes`` holds
the bounds."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections.abc import Mapping
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

KEY_PATTERN = r"^[a-z][a-z0-9_]{0,47}$"
# HA limits a state to 255 characters.
TEXT_MAX_CHARS = 255
MAX_OPTIONS = 100
# The total UTF-8 size of the options of one output (review M2). It keeps the
# link form of one output small, so the agent snapshot stays small.
MAX_OPTIONS_BYTES = 4096
DEFAULT_MAX_OUTPUTS = 100
# The most managed devices of one agent (TASK-137). A runaway bound, far
# above normal use: a home has tens of rooms, not hundreds.
MAX_DEVICES = 50
# Output attributes (TASK-152, TASK-253). An attribute value is any JSON
# value. The bounds are the bounds of HA:
# - The HA recorder stores at most 16384 bytes of attributes for one state
#   (``MAX_STATE_ATTRS_BYTES``). Above that it stores no attributes. The
#   bytes include the attributes that HA sets itself: ``friendly_name`` (a
#   device name of 100 and an output name of 64 characters), the unit (32),
#   ``device_class``, ``state_class`` and ``icon`` (64). With 4 bytes for
#   each character they take about 1010 bytes as UTF-8 JSON, so
#   HA_ATTRIBUTES_ROOM_BYTES keeps twice that. A test checks the worst
#   case. The recorder does not store ``options``.
# - HA encodes states with orjson. orjson refuses an integer outside the
#   64-bit range (signed or unsigned) and a nesting depth of 255 or more.
#   An HA message holds the attributes at most 6 levels deep.
# MAX_ATTRIBUTES_BYTES counts compact JSON in the encoding of the link
# (UTF-8, ``ensure_ascii`` off), as orjson writes it.
HA_MAX_ATTRIBUTES_BYTES = 16384
HA_ATTRIBUTES_ROOM_BYTES = 2048
MAX_ATTRIBUTES_BYTES = HA_MAX_ATTRIBUTES_BYTES - HA_ATTRIBUTES_ROOM_BYTES
# The deepest nesting of an attribute value: a list or an object in an
# attribute is depth 1.
MAX_ATTRIBUTE_DEPTH = 240
ATTRIBUTE_INT_MIN = -(2**63)
ATTRIBUTE_INT_MAX = 2**64 - 1
ATTRIBUTE_NAME_PATTERN = r"^[a-z][a-z0-9_]*$"
_ATTRIBUTE_NAME = re.compile(ATTRIBUTE_NAME_PATTERN)
# The attribute names that HA sets itself. An extra state attribute with one
# of these names can hide or replace the value of HA (for example the unit
# or the options), so the app refuses them. The integration drops them too.
RESERVED_ATTRIBUTES = frozenset(
    {
        "assumed_state",
        "attribution",
        "device_class",
        "editable",
        "entity_picture",
        "friendly_name",
        "icon",
        "last_reset",
        "options",
        "restored",
        "state_class",
        "supported_features",
        "unit_of_measurement",
    }
)
# A cheap bound before ``str(int)``: 850 bits are more than 255 digits.
_MAX_INT_BITS = 850


def _safe_text(value: str) -> str:
    """Refuse control and format characters (review N1).

    Unicode class Cc holds the C0 and C1 controls and DEL. Class Cf holds
    the format characters, for example bidi overrides and zero-width
    characters. A name with them can look like another name in HA.
    """
    for char in value:
        if unicodedata.category(char) in {"Cc", "Cf"}:
            msg = f"the text has a control or format character U+{ord(char):04X}"
            raise ValueError(msg)
    return value


SafeText = AfterValidator(_safe_text)
Key = Annotated[str, StringConstraints(pattern=KEY_PATTERN)]
OutputName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=64),
    SafeText,
]
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
Unit = Annotated[str, StringConstraints(min_length=1, max_length=32), SafeText]
Icon = Annotated[str, StringConstraints(pattern=r"^mdi:[a-z0-9-]{1,60}$")]
Option = Annotated[str, StringConstraints(min_length=1, max_length=100), SafeText]
Platform = Literal["sensor", "binary_sensor"]
StateClass = Literal["measurement", "total", "total_increasing"]

# HA sensor device classes whose state is not a number. hagent does not
# support date and timestamp sensors: their HA value is a date object.
_TEXT_DEVICE_CLASSES = frozenset({"enum"})
_DENIED_DEVICE_CLASSES = frozenset({"date", "timestamp"})

# The device classes of HA Core 2026.10 (review N2). The integration drops a
# device class that its HA Core does not know, so the app refuses it early.
SENSOR_DEVICE_CLASSES = frozenset(
    {
        "absolute_humidity", "apparent_power", "aqi", "area",
        "atmospheric_pressure", "battery", "blood_glucose_concentration",
        "carbon_dioxide", "carbon_monoxide", "conductivity", "current",
        "data_rate", "data_size", "distance", "duration", "energy",
        "energy_distance", "energy_storage", "enum", "frequency", "gas",
        "humidity", "illuminance", "irradiance", "moisture", "monetary",
        "nitrogen_dioxide", "nitrogen_monoxide", "nitrous_oxide", "ozone", "ph",
        "pm1", "pm10", "pm25", "pm4", "power", "power_factor", "precipitation",
        "precipitation_intensity", "pressure", "radon", "reactive_energy",
        "reactive_power", "signal_strength", "sound_pressure", "speed",
        "sulphur_dioxide", "temperature", "temperature_delta", "uptime",
        "volatile_organic_compounds", "volatile_organic_compounds_parts",
        "voltage", "volume", "volume_flow_rate", "volume_storage", "water",
        "weight", "wind_direction", "wind_speed",
    }
)  # fmt: skip
BINARY_SENSOR_DEVICE_CLASSES = frozenset(
    {
        "battery", "battery_charging", "carbon_monoxide", "cold",
        "connectivity", "door", "garage_door", "gas", "glass_break", "heat",
        "light", "lock", "moisture", "motion", "moving", "occupancy",
        "opening", "plug", "power", "presence", "problem", "running", "safety",
        "smoke", "sound", "tamper", "update", "vibration", "window",
    }
)  # fmt: skip

type ValueKind = Literal["bool", "enum", "number", "text"]


class OutputSpec(BaseModel):
    """One managed output. Unknown keys fail.

    ``key`` and ``platform`` are fixed after the create: the HA unique ID
    depends on them.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: Key
    name: OutputName
    platform: Platform
    unit: Unit | None = None
    device_class: Slug | None = None
    state_class: StateClass | None = None
    options: (
        Annotated[list[Option], Field(min_length=1, max_length=MAX_OPTIONS)] | None
    ) = None
    icon: Icon | None = None
    # The key of one managed device of the agent (TASK-137). ``None`` keeps
    # the output on the agent device.
    device: Key | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.platform == "binary_sensor":
            for field in ("unit", "state_class", "options"):
                if getattr(self, field) is not None:
                    msg = f"a binary_sensor has no {field}"
                    raise ValueError(msg)
            if (
                self.device_class is not None
                and self.device_class not in BINARY_SENSOR_DEVICE_CLASSES
            ):
                msg = (
                    f"device_class {self.device_class} is not an HA binary_sensor class"
                )
                raise ValueError(msg)
            return self
        if self.device_class in _DENIED_DEVICE_CLASSES:
            msg = f"device_class {self.device_class} is not supported"
            raise ValueError(msg)
        if (
            self.device_class is not None
            and self.device_class not in SENSOR_DEVICE_CLASSES
        ):
            msg = f"device_class {self.device_class} is not an HA sensor class"
            raise ValueError(msg)
        if self.options is not None:
            size = sum(len(o.encode()) for o in self.options)
            if size > MAX_OPTIONS_BYTES:
                msg = f"the options have at most {MAX_OPTIONS_BYTES} bytes in total"
                raise ValueError(msg)
            if len(set(self.options)) != len(self.options):
                msg = "options must be unique"
                raise ValueError(msg)
            if self.device_class not in {None, "enum"}:
                msg = "an enum sensor (options) has the device_class enum"
                raise ValueError(msg)
            if self.unit is not None or self.state_class is not None:
                msg = "an enum sensor (options) has no unit and no state_class"
                raise ValueError(msg)
        elif self.device_class == "enum":
            msg = "the device_class enum needs options"
            raise ValueError(msg)
        return self

    @property
    def value_kind(self) -> ValueKind:
        """The kind of value that the output takes."""
        if self.platform == "binary_sensor":
            return "bool"
        if self.options is not None:
            return "enum"
        if (
            self.unit is not None
            or self.state_class is not None
            or (
                self.device_class is not None
                and self.device_class not in _TEXT_DEVICE_CLASSES
            )
        ):
            return "number"
        return "text"

    def to_data(self) -> dict[str, Any]:
        """The JSON form that the store keeps. ``enum`` is set for options."""
        data = self.model_dump(mode="json", exclude_none=True)
        if self.options is not None:
            data["device_class"] = "enum"
        return data


AreaRef = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    SafeText,
]


class DeviceSpec(BaseModel):
    """One managed device (TASK-137). Unknown keys fail.

    A **managed device** is an HA device that an agent defines. The
    integration puts the outputs that name its key on it, below the agent
    device (``via_device``). ``key`` is fixed after the create: the HA
    identifier depends on it. ``suggested_area`` is an HA area ID or name.
    The integration applies it only when it creates the device, so a later
    change of the area in HA wins. ``model`` is the model text of the HA
    device.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: Key
    name: OutputName
    suggested_area: AreaRef | None = None
    model: OutputName | None = None

    def to_data(self) -> dict[str, Any]:
        """The JSON form that the store keeps."""
        return self.model_dump(mode="json", exclude_none=True)


class OutputValueError(ValueError):
    """A value does not fit its output."""


def check_value(spec: OutputSpec, value: Any) -> Any:
    """Return ``value`` in its stored form. Raise ``OutputValueError``."""
    if value is None:
        return None
    kind = spec.value_kind
    if kind == "bool":
        if not isinstance(value, bool):
            msg = f"{spec.key}: a binary_sensor takes true or false"
            raise OutputValueError(msg)
        return value
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, int | float):
            msg = f"{spec.key}: this sensor takes a number"
            raise OutputValueError(msg)
        _check_number(spec, value)
        return value
    if not isinstance(value, str):
        msg = f"{spec.key}: this sensor takes a text"
        raise OutputValueError(msg)
    if kind == "enum":
        assert spec.options is not None  # noqa: S101 - the kind says so
        if value not in spec.options:
            msg = f"{spec.key}: the value must be one of the options"
            raise OutputValueError(msg)
        return value
    if len(value) > TEXT_MAX_CHARS:
        msg = f"{spec.key}: a text value has at most {TEXT_MAX_CHARS} characters"
        raise OutputValueError(msg)
    return value


def _check_number(spec: OutputSpec, value: int | float) -> None:
    """Refuse a number that is not finite or longer than an HA state.

    A very large int makes ``math.isfinite`` raise ``OverflowError``. An
    int with more than 255 digits makes HA show ``unknown`` (review L1).
    """
    too_long = f"{spec.key}: the number has at most {TEXT_MAX_CHARS} characters"
    if isinstance(value, int):
        if value.bit_length() > _MAX_INT_BITS or len(str(value)) > TEXT_MAX_CHARS:
            raise OutputValueError(too_long)
        return
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        msg = f"{spec.key}: the number must be finite"
        raise OutputValueError(msg)


def check_attributes(key: str, attributes: Any) -> dict[str, Any]:
    """Return the attributes of a value write of output ``key`` in their
    stored form: an object, sorted by name. ``None`` is no attributes.
    Raise ``OutputValueError``."""
    if attributes is None:
        return {}
    if not isinstance(attributes, dict):
        msg = f"{key}: the attributes must be an object"
        raise OutputValueError(msg)
    for name, value in attributes.items():
        if not isinstance(name, str) or not _ATTRIBUTE_NAME.fullmatch(name):
            msg = (
                f"{key}: the attribute name {name!r} must be a-z, 0-9 and _, "
                "and start with a letter"
            )
            raise OutputValueError(msg)
        if name in RESERVED_ATTRIBUTES:
            msg = f"{key}: HA sets the attribute {name!r}; use another name"
            raise OutputValueError(msg)
        _check_attribute_value(key, name, value, 0)
    size = attributes_size(attributes)
    if size > MAX_ATTRIBUTES_BYTES:
        msg = (
            f"{key}: the attributes have {size} bytes as JSON, more than "
            f"{MAX_ATTRIBUTES_BYTES}"
        )
        raise OutputValueError(msg)
    return dict(sorted(attributes.items()))


def attributes_size(attributes: Mapping[str, Any]) -> int:
    """The size of ``attributes`` as compact UTF-8 JSON, in bytes."""
    return len(
        json.dumps(attributes, ensure_ascii=False, separators=(",", ":")).encode()
    )


def _check_attribute_value(key: str, name: str, value: Any, depth: int) -> None:
    """An attribute value is a JSON value: a text, a finite number in the
    orjson range, a bool, null, a list or an object with text keys."""
    if value is None or isinstance(value, bool | str):
        return
    if isinstance(value, int):
        if not ATTRIBUTE_INT_MIN <= value <= ATTRIBUTE_INT_MAX:
            msg = (
                f"{key}: an integer in the attribute {name!r} is outside the "
                f"range {ATTRIBUTE_INT_MIN} to {ATTRIBUTE_INT_MAX}"
            )
            raise OutputValueError(msg)
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            msg = f"{key}: a number in the attribute {name!r} must be finite"
            raise OutputValueError(msg)
        return
    if isinstance(value, list | dict):
        if depth >= MAX_ATTRIBUTE_DEPTH:
            msg = (
                f"{key}: the attribute {name!r} has more than "
                f"{MAX_ATTRIBUTE_DEPTH} levels of lists and objects"
            )
            raise OutputValueError(msg)
        if isinstance(value, dict):
            for item_key, item in value.items():
                if not isinstance(item_key, str):
                    msg = (
                        f"{key}: an object in the attribute {name!r} has a "
                        "key that is not a text"
                    )
                    raise OutputValueError(msg)
                _check_attribute_value(key, name, item, depth + 1)
        else:
            for item in value:
                _check_attribute_value(key, name, item, depth + 1)
        return
    msg = f"{key}: the attribute {name!r} must be a JSON value"
    raise OutputValueError(msg)


def same_write(
    value: Any, attributes: dict[str, Any], other: Any, other_attributes: Any
) -> bool:
    """True if two writes have the same value and the same attributes.

    The value check uses Python equality, so ``21`` after ``21.0`` is a
    confirmation. ``check_value`` refuses a bool for a number and a number
    for a binary_sensor, so ``1`` and ``True`` cannot both be valid values
    of one output. The attribute check compares the JSON forms: an
    attribute can be ``1``, ``1.0`` or ``true``, and HA shows them
    differently.
    """
    return value == other and _canonical(attributes or {}) == _canonical(
        other_attributes or {}
    )


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def parse_spec(data: Any) -> OutputSpec:
    """Validate a spec. Raise ``ValidationError``."""
    return OutputSpec.model_validate(data)


__all__ = [
    "ATTRIBUTE_INT_MAX",
    "ATTRIBUTE_INT_MIN",
    "ATTRIBUTE_NAME_PATTERN",
    "DEFAULT_MAX_OUTPUTS",
    "HA_ATTRIBUTES_ROOM_BYTES",
    "HA_MAX_ATTRIBUTES_BYTES",
    "KEY_PATTERN",
    "MAX_ATTRIBUTES_BYTES",
    "MAX_ATTRIBUTE_DEPTH",
    "MAX_DEVICES",
    "MAX_OPTIONS_BYTES",
    "RESERVED_ATTRIBUTES",
    "DeviceSpec",
    "OutputSpec",
    "OutputValueError",
    "ValidationError",
    "attributes_size",
    "check_attributes",
    "check_value",
    "parse_spec",
    "same_write",
]
