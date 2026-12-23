"""The declared number inputs of code agents (TASK-83)."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import HagentConfigEntry, HagentInputEntity, ha_enum, setup_input_platform

DEFAULT_MIN = 0.0
DEFAULT_MAX = 100.0
DEFAULT_STEP = 1.0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a number for each declared number input."""
    setup_input_platform(hass, entry, async_add_entities, "number", HagentInputNumber)


def _number(value: object, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return default
    return float(value)


class HagentInputNumber(HagentInputEntity, NumberEntity):
    """A number. Each change starts one invocation of the agent code."""

    @property
    def native_value(self) -> float | None:
        """The value from the app, or ``None`` (unknown)."""
        value = self.input_value
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
        return float(value)

    @property
    def native_min_value(self) -> float:
        """The lowest value."""
        return _number((self.spec or {}).get("min"), DEFAULT_MIN)

    @property
    def native_max_value(self) -> float:
        """The highest value."""
        return _number((self.spec or {}).get("max"), DEFAULT_MAX)

    @property
    def native_step(self) -> float:
        """The input step."""
        return _number((self.spec or {}).get("step"), DEFAULT_STEP)

    @property
    def native_unit_of_measurement(self) -> str | None:
        """The unit of the input."""
        unit = (self.spec or {}).get("unit")
        return str(unit) if unit else None

    @property
    def mode(self) -> NumberMode:
        """The display mode."""
        return ha_enum(NumberMode, (self.spec or {}).get("mode")) or NumberMode.AUTO

    async def async_set_native_value(self, value: float) -> None:
        """Send the new value to the app."""
        await self._send(int(value) if float(value).is_integer() else value)
