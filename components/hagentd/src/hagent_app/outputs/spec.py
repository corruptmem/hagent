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
- A **time sensor** (the ``device_class`` ``date``, ``timestamp`` or ``uptime``): a
  date, or a time with an offset (``hagent_app.entities.times``, TASK-272).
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
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StringConstraints,
    ValidationError,
    ValidationInfo,
    model_validator,
)
from yarl import URL

from hagent_app.entities import fan, location, times, todo, units
from hagent_app.entities.fields import FieldError, is_text, one_of

KEY_PATTERN = r"^[a-z][a-z0-9_]{0,47}$"
# HA limits a state to 255 characters.
TEXT_MAX_CHARS = 255
MAX_OPTIONS = 100
# The event types of an event, and each mode list of a climate or a fan.
MAX_MODES = 50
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
# The room for the value of one output in the link form (review R2): a text
# of 255 characters is at most 1530 bytes as JSON (``\\u`` escapes), and
# ``value_at`` adds about 30 bytes. The room does not hold the attributes
# (TASK-152): the size check counts them at their actual size, and a write
# with attributes that do not fit fails (``outputs.component._link_size``).
VALUE_ROOM_BYTES = 1600
# ``"last_reset": "<time>", `` of a sensor with the state class ``total``, the
# only state that a value of the largest size can have.
LAST_RESET_ROOM_BYTES = 60
# The attributes that HA sets for one platform only.
_PLATFORM_ATTRIBUTES: Mapping[str, frozenset[str]] = {
    "event": frozenset({"event_type", "event_types"}),
    # An image takes no attributes now. HA gives a browser the image for this token.
    "image": frozenset({"access_token"}),
    "device_tracker": frozenset(
        {
            "gps_accuracy",
            "in_zones",
            "latitude",
            "longitude",
            "source_type",
            "tracking_type",
        }
    ),
    "fan": frozenset(
        {
            "direction",
            "oscillating",
            "percentage",
            "percentage_step",
            "preset_mode",
            "preset_modes",
        }
    ),
}
# A cheap bound before ``str(int)``: 850 bits are more than 255 digits.
_MAX_INT_BITS = 850


def _safe_text(value: str) -> str:
    """Refuse control and format characters (review N1).

    Unicode class Cc holds the C0 and C1 controls and DEL. Class Cf holds
    the format characters, for example bidi overrides and zero-width
    characters. A name with them can look like another name in HA.
    """
    if not is_text(value):
        msg = "the text has half of a character (a lone surrogate)"
        raise ValueError(msg)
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
StateClass = Literal["measurement", "measurement_angle", "total", "total_increasing"]
Attribution = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=255),
    SafeText,
]

# HA sensor device classes whose state is not a number.
_TEXT_DEVICE_CLASSES = frozenset({"enum"})
_MOMENT_DEVICE_CLASSES = frozenset({"timestamp", "uptime"})
TIME_DEVICE_CLASSES = _MOMENT_DEVICE_CLASSES | {"date"}
# The validation context of a spec that the store holds already.
_STORED = {"stored": True}

# The device classes of HA Core 2026.10 (review N2). The integration drops a
# device class that its HA Core does not know, so the app refuses it early.
SENSOR_DEVICE_CLASSES = frozenset(
    {
        "absolute_humidity", "apparent_power", "aqi", "area",
        "atmospheric_pressure", "battery", "blood_glucose_concentration",
        "carbon_dioxide", "carbon_monoxide", "conductivity", "current",
        "data_rate", "data_size", "date", "distance", "duration", "energy",
        "energy_distance", "energy_storage", "enum", "frequency", "gas",
        "humidity", "illuminance", "irradiance", "moisture", "monetary",
        "nitrogen_dioxide", "nitrogen_monoxide", "nitrous_oxide", "ozone", "ph",
        "pm1", "pm10", "pm25", "pm4", "power", "power_factor", "precipitation",
        "precipitation_intensity", "pressure", "radon", "reactive_energy",
        "reactive_power", "signal_strength", "sound_pressure", "speed",
        "sulphur_dioxide", "temperature", "temperature_delta", "timestamp", "uptime",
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

type ValueKind = Literal["bool", "enum", "number", "text", "date", "moment"]


class OutputBase(BaseModel):
    """The fields of each managed output. Unknown keys fail.

    ``key`` and ``platform`` are fixed after the create: the HA unique ID
    depends on them. A field that the agent does not set stays out of the stored
    form, so that a spec from before the field stays the same spec.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: Key
    name: OutputName
    icon: Icon | None = None
    # The key of one managed device of the agent (TASK-137). ``None`` keeps
    # the output on the agent device.
    device: Key | None = None
    # HA refuses the category ``config`` for an entity with no control.
    entity_category: Literal["diagnostic"] | None = None
    # HA reads these two only when it first registers the entity.
    enabled_default: StrictBool | None = None
    visible_default: StrictBool | None = None
    attribution: Attribution | None = None

    def to_data(self) -> dict[str, Any]:
        """The JSON form that the store keeps."""
        return self.model_dump(mode="json", exclude_none=True)


def _modes(options: list[str]) -> list[str]:
    if len(set(options)) != len(options):
        msg = "the modes must be unique"
        raise ValueError(msg)
    if sum(len(o.encode()) for o in options) > MAX_OPTIONS_BYTES:
        msg = f"the modes have at most {MAX_OPTIONS_BYTES} bytes in total"
        raise ValueError(msg)
    return options


Modes = Annotated[
    list[Option],
    Field(min_length=1, max_length=MAX_MODES),
    AfterValidator(_modes),
]


class FanFields(BaseModel):
    """The spec fields of a fan (``hagent_app.entities.fan``)."""

    # How many speeds the fan has. ``None``: it has no speed.
    speed_count: Annotated[StrictInt, Field(ge=1, le=100)] | None = None
    preset_modes: Modes | None = None
    oscillate: StrictBool | None = None
    direction: StrictBool | None = None


class SensorSpec(OutputBase):
    """A ``sensor`` or a ``binary_sensor``."""

    platform: Platform
    unit: Unit | None = None
    device_class: Slug | None = None
    state_class: StateClass | None = None
    options: (
        Annotated[list[Option], Field(min_length=1, max_length=MAX_OPTIONS)] | None
    ) = None
    # How many decimals HA shows, and the unit in which HA shows the number.
    suggested_display_precision: Annotated[StrictInt, Field(ge=0, le=15)] | None = None
    suggested_unit: Unit | None = None

    @model_validator(mode="after")
    def _check(self, info: ValidationInfo) -> Self:
        if self.platform == "binary_sensor":
            for field in (
                "unit",
                "state_class",
                "options",
                "suggested_display_precision",
                "suggested_unit",
            ):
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
        # Before TASK-272, an ``uptime`` sensor could have a unit.
        if not (self.device_class == "uptime" and info.context == _STORED):
            self._check_new()
        return self

    def _check_new(self) -> None:
        """The checks of the options that TASK-272 added. HA raises an error or
        ignores the option when one of them fails."""
        kind = self.value_kind
        if kind in {"date", "moment"}:
            for field in ("unit", "state_class"):
                if getattr(self, field) is not None:
                    msg = f"the device_class {self.device_class} has no {field}"
                    raise ValueError(msg)
        if self.state_class == "measurement_angle":
            if units.canonical(self.unit) not in units.ANGLE_UNITS:
                msg = "the state_class measurement_angle needs the unit °"
                raise ValueError(msg)
            if self.device_class not in {None, *units.ANGLE_DEVICE_CLASSES}:
                msg = (
                    "the state_class measurement_angle does not go with the "
                    f"device_class {self.device_class}"
                )
                raise ValueError(msg)
        for field in ("suggested_display_precision", "suggested_unit"):
            if getattr(self, field) is not None and kind != "number":
                msg = f"{field} is only for a sensor with a number"
                raise ValueError(msg)
        if self.suggested_unit is not None and not units.converts(
            self.device_class, self.unit, self.suggested_unit
        ):
            msg = (
                f"HA cannot convert {self.unit} to the suggested_unit "
                f"{self.suggested_unit} for this device_class"
            )
            raise ValueError(msg)

    @property
    def value_kind(self) -> ValueKind:
        """The kind of value that the output takes."""
        if self.platform == "binary_sensor":
            return "bool"
        if self.options is not None:
            return "enum"
        if self.device_class == "date":
            return "date"
        if self.device_class in _MOMENT_DEVICE_CLASSES:
            return "moment"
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
        data = super().to_data()
        if self.options is not None:
            data["device_class"] = "enum"
        return data


class FanOutputSpec(OutputBase, FanFields):
    """A read-only fan: HA shows it and offers no control."""

    platform: Literal["fan"]


class TodoOutputSpec(OutputBase):
    """A read-only to-do list."""

    platform: Literal["todo"]


class EventSpec(OutputBase):
    """An event entity. A value write fires the event ``value``."""

    platform: Literal["event"]
    event_types: Modes
    device_class: Literal["button", "doorbell", "motion"] | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.device_class == "doorbell" and "ring" not in self.event_types:
            msg = "the device_class doorbell needs the event type ring"
            raise ValueError(msg)
        return self


class TrackerSpec(OutputBase):
    """A device tracker (``hagent_app.entities.location``)."""

    platform: Literal["device_tracker"]
    source_type: Literal["gps", "router", "bluetooth", "bluetooth_le"] = "gps"


class ImageSpec(OutputBase):
    """An image (``hagent_app.outputs.images``)."""

    platform: Literal["image"]

    @model_validator(mode="after")
    def _check(self) -> Self:
        # ``PUT /outputs/devices/image`` makes the device ``image``.
        if self.key == "devices":
            msg = "an image output cannot have the key devices"
            raise ValueError(msg)
        return self


type OutputSpec = (
    SensorSpec | FanOutputSpec | TodoOutputSpec | EventSpec | TrackerSpec | ImageSpec
)
# The model of each platform.
_MODELS: Mapping[str, type[OutputSpec]] = {
    "sensor": SensorSpec,
    "binary_sensor": SensorSpec,
    "fan": FanOutputSpec,
    "todo": TodoOutputSpec,
    "event": EventSpec,
    "device_tracker": TrackerSpec,
    "image": ImageSpec,
}


def _web_url(value: str) -> str:
    """An ``http`` or ``https`` URL with a host and with no user name."""
    try:
        parts = urlsplit(value)
        good = parts.scheme in {"http", "https"} and bool(parts.hostname)
        good = good and (parts.port is None or parts.port > 0)
        # HA reads the URL with yarl, and drops one whose host has no valid form.
        good = good and bool(URL(value).host)
    except ValueError:
        good = False
    if not good or any(c.isspace() for c in value) or "\\" in value:
        msg = "the URL must be an http or https URL with a host"
        raise ValueError(msg)
    if "@" in parts.netloc:
        msg = "the URL must have no user name and no password"
        raise ValueError(msg)
    return value


WebUrl = Annotated[
    str,
    StringConstraints(min_length=1, max_length=500),
    SafeText,
    AfterValidator(_web_url),
]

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
    # More texts of the HA device page (TASK-272).
    manufacturer: OutputName | None = None
    model_id: OutputName | None = None
    sw_version: OutputName | None = None
    hw_version: OutputName | None = None
    serial_number: OutputName | None = None
    configuration_url: WebUrl | None = None

    def to_data(self) -> dict[str, Any]:
        """The JSON form that the store keeps."""
        return self.model_dump(mode="json", exclude_none=True)


class OutputValueError(ValueError):
    """A value does not fit its output."""


def check_value(  # noqa: PLR0911, PLR0912 - one case for each kind
    spec: OutputSpec, value: Any
) -> Any:
    """Return ``value`` in its stored form. Raise ``OutputValueError``."""
    if value is None:
        return None
    if isinstance(spec, ImageSpec):
        return value  # only ``OutputsComponent.set_image`` makes it
    if not isinstance(spec, SensorSpec):
        return _object_value(spec, value)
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
    if kind in {"date", "moment"}:
        parse, form = (
            (times.parse_date, times.DATE_FORM)
            if kind == "date"
            else (times.parse_moment, times.MOMENT_FORM)
        )
        parsed = parse(value)
        if parsed is None:
            msg = f"{spec.key}: the device_class {spec.device_class} takes {form}"
            raise OutputValueError(msg)
        return parsed
    if isinstance(value, str) and len(value) > TEXT_MAX_CHARS:
        msg = f"{spec.key}: a text value has at most {TEXT_MAX_CHARS} characters"
        raise OutputValueError(msg)
    if not is_text(value):
        msg = f"{spec.key}: this sensor takes a text of whole characters"
        raise OutputValueError(msg)
    if kind == "enum":
        assert spec.options is not None  # noqa: S101 - the kind says so
        if value not in spec.options:
            msg = f"{spec.key}: the value must be one of the options"
            raise OutputValueError(msg)
        return value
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


def _object_value(
    spec: FanOutputSpec | TodoOutputSpec | EventSpec | TrackerSpec, value: Any
) -> Any:
    try:
        if isinstance(spec, EventSpec):
            return one_of("the value", value, spec.event_types)
        if isinstance(spec, TrackerSpec):
            return location.value(value)
        if isinstance(spec, TodoOutputSpec):
            return todo.full(value)
        # The value is always the full one: a field that is not there is unknown.
        given = value
        if isinstance(value, dict):
            given = {k: v for k, v in value.items() if v is not None} or value
        return fan.apply(spec, {}, {}, given)[0]
    except FieldError as err:
        msg = f"{spec.key}: {err}"
        raise OutputValueError(msg) from None


def value_room(spec: OutputSpec) -> int:
    """The most bytes of a value of the output with its times and its context ID in
    the snapshot of the link."""
    if isinstance(spec, TodoOutputSpec):
        return VALUE_ROOM_BYTES + todo.MAX_BYTES
    if isinstance(spec, FanOutputSpec):
        return VALUE_ROOM_BYTES + len(json.dumps(fan.widest(spec)))
    if isinstance(spec, TrackerSpec):
        zones = {"in_zones": ["z" * 105] * location.MAX_ZONES}
        return VALUE_ROOM_BYTES + len(json.dumps(zones))
    # A type of an event is shorter than the longest text.
    total = isinstance(spec, SensorSpec) and spec.state_class == "total"
    return VALUE_ROOM_BYTES + (LAST_RESET_ROOM_BYTES if total else 0)


def history_value(platform: str, value: Any) -> Any:
    """The value for the write history. A list has a short form, so that the
    history of a large list stays small. A position never goes there."""
    if platform == "device_tracker":
        return None
    return todo.summary(value) if platform == "todo" else value


def check_platform_attributes(spec: OutputSpec, attributes: Mapping[str, Any]) -> None:
    """Refuse an attribute that HA itself sets for the platform."""
    names = _PLATFORM_ATTRIBUTES.get(spec.platform, frozenset())
    for name in sorted(names & set(attributes)):
        msg = f"{spec.key}: HA sets the attribute {name!r}; use another name"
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
    if value is None or isinstance(value, bool) or is_text(value):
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
                if not is_text(item_key):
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


def check_state(
    spec: OutputSpec, *, available: Any = None, last_reset: Any = None
) -> dict[str, Any]:
    """What goes with a value but is not the value, in its stored form
    (TASK-272). Raise ``OutputValueError``."""
    if available is not None and not isinstance(available, bool):
        msg = f"{spec.key}: available is true or false"
        raise OutputValueError(msg)
    if last_reset is None:
        return {} if available in {None, True} else {"available": False}
    if not isinstance(spec, SensorSpec) or spec.state_class != "total":
        msg = f"{spec.key}: last_reset is only for a sensor with the state_class total"
        raise OutputValueError(msg)
    moment = times.parse_moment(last_reset)
    if moment is None or available is False:
        msg = f"{spec.key}: last_reset is {times.MOMENT_FORM}, and it goes with a value"
        raise OutputValueError(msg)
    return {"last_reset": moment}


def parse_spec(data: Any, *, stored: bool = False) -> OutputSpec:
    """Validate a spec. Raise ``ValidationError``. ``stored``: the store holds the
    spec, so a rule that is newer than the spec must not refuse it."""
    platform = data.get("platform") if isinstance(data, Mapping) else None
    model = _MODELS.get(platform, SensorSpec) if isinstance(platform, str) else None
    return (model or SensorSpec).model_validate(
        data, context=_STORED if stored else None
    )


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
    "EventSpec",
    "FanFields",
    "FanOutputSpec",
    "ImageSpec",
    "Modes",
    "OutputBase",
    "OutputSpec",
    "OutputValueError",
    "SensorSpec",
    "TodoOutputSpec",
    "TrackerSpec",
    "ValidationError",
    "attributes_size",
    "check_attributes",
    "check_platform_attributes",
    "check_state",
    "check_value",
    "history_value",
    "parse_spec",
    "same_write",
    "value_room",
]
