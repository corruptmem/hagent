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
"""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal, Self

from pydantic import (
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
DEFAULT_MAX_OUTPUTS = 100

Key = Annotated[str, StringConstraints(pattern=KEY_PATTERN)]
OutputName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\x00-\x1f]+$"
    ),
]
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
Unit = Annotated[
    str, StringConstraints(min_length=1, max_length=32, pattern=r"^[^\x00-\x1f]+$")
]
Icon = Annotated[str, StringConstraints(pattern=r"^mdi:[a-z0-9-]{1,60}$")]
Option = Annotated[
    str, StringConstraints(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")
]
Platform = Literal["sensor", "binary_sensor"]
StateClass = Literal["measurement", "total", "total_increasing"]

# HA sensor device classes whose state is not a number. hagent does not
# support date and timestamp sensors: their HA value is a date object.
_TEXT_DEVICE_CLASSES = frozenset({"enum"})
_DENIED_DEVICE_CLASSES = frozenset({"date", "timestamp"})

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

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.platform == "binary_sensor":
            for field in ("unit", "state_class", "options"):
                if getattr(self, field) is not None:
                    msg = f"a binary_sensor has no {field}"
                    raise ValueError(msg)
            return self
        if self.device_class in _DENIED_DEVICE_CLASSES:
            msg = f"device_class {self.device_class} is not supported"
            raise ValueError(msg)
        if self.options is not None:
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
        if not math.isfinite(value):
            msg = f"{spec.key}: the number must be finite"
            raise OutputValueError(msg)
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


def parse_spec(data: Any) -> OutputSpec:
    """Validate a spec. Raise ``ValidationError``."""
    return OutputSpec.model_validate(data)


__all__ = [
    "DEFAULT_MAX_OUTPUTS",
    "KEY_PATTERN",
    "OutputSpec",
    "OutputValueError",
    "ValidationError",
    "check_value",
    "parse_spec",
]
