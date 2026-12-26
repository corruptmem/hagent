"""The managed date inputs of agents (TASK-272)."""

from __future__ import annotations

from datetime import date

from homeassistant.components.date import DateEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import HagentConfigEntry, HagentInputEntity, setup_input_platform
from .values import parse_date


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add an entity for each managed date input."""
    setup_input_platform(hass, entry, async_add_entities, "date", HagentInputDate)


class HagentInputDate(HagentInputEntity, DateEntity):
    """A date. Each change becomes an inbox item of the agent."""

    item_platform = "date"

    @property
    def native_value(self) -> date | None:
        """The value from the app, or ``None`` (unknown)."""
        return parse_date(self.input_value)

    async def async_set_value(self, value: date) -> None:
        """Send the new value to the app."""
        await self._send(value.isoformat())
