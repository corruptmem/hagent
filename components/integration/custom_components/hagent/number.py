"""The managed number inputs of agents (TASK-83, TASK-271)."""

from __future__ import annotations

from homeassistant.components.number import (
    AMBIGUOUS_UNITS,
    DEVICE_CLASS_UNITS,
    NumberDeviceClass,
    NumberEntity,
    NumberMode,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import HagentConfigEntry, HagentInputEntity, ha_enum, setup_input_platform
from .values import number, text

DEFAULT_MIN = 0.0
DEFAULT_MAX = 100.0
DEFAULT_STEP = 1.0
# The decimal digits of a value after a unit conversion.
CONVERTED_DIGITS = 4


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a number for each managed number input."""
    setup_input_platform(hass, entry, async_add_entities, "number", HagentInputNumber)


class HagentInputNumber(HagentInputEntity, NumberEntity):
    """A number. Each change becomes an inbox item of the agent."""

    item_platform = "number"

    @property
    def device_class(self) -> NumberDeviceClass | None:
        """The device class of the input, if HA permits it with the unit."""
        found = ha_enum(NumberDeviceClass, self.option("device_class"))
        units = None if found is None else DEVICE_CLASS_UNITS.get(found)
        unit = self.native_unit_of_measurement
        if units is not None and AMBIGUOUS_UNITS.get(unit, unit) not in units:
            return None
        return found

    @property
    def native_value(self) -> float | None:
        """The value from the app, or ``None`` (unknown)."""
        value = number(self.input_value)
        return None if value is None else float(value)

    @property
    def native_min_value(self) -> float:
        """The lowest value."""
        return self._limit("min", DEFAULT_MIN)

    @property
    def native_max_value(self) -> float:
        """The highest value."""
        return self._limit("max", DEFAULT_MAX)

    @property
    def native_step(self) -> float:
        """The input step."""
        step = self._limit("step", DEFAULT_STEP)
        return step if step > 0 else DEFAULT_STEP

    def _limit(self, name: str, default: float) -> float:
        found = number(self.option(name))
        return default if found is None else float(found)

    @property
    def native_unit_of_measurement(self) -> str | None:
        """The unit of the input."""
        return text(self.option("unit"))

    @property
    def mode(self) -> NumberMode:
        """The display mode."""
        return ha_enum(NumberMode, self.option("mode")) or NumberMode.AUTO

    async def async_set_native_value(self, value: float) -> None:
        """Send the new value to the app. HA converts a value from the unit
        that it shows, and that leaves digits that nobody entered.

        ``unit`` names the unit of the number: the app refuses the command
        when the input has another unit by then (link revision 23)."""
        unit = self.native_unit_of_measurement
        if unit != self.unit_of_measurement:
            value = round(value, CONVERTED_DIGITS)
        await self._send(
            int(value) if float(value).is_integer() else value, {"unit": unit}
        )
