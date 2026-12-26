"""The managed time inputs of agents (TASK-272)."""

from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import HagentConfigEntry, HagentInputEntity, setup_input_platform
from .values import parse_time


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add an entity for each managed time input."""
    setup_input_platform(hass, entry, async_add_entities, "time", HagentInputTime)


class HagentInputTime(HagentInputEntity, TimeEntity):
    """A time of day. Each change becomes an inbox item of the agent."""

    item_platform = "time"

    @property
    def native_value(self) -> time | None:
        """The value from the app, or ``None`` (unknown)."""
        return parse_time(self.input_value)

    async def async_set_value(self, value: time) -> None:
        """Send the new value to the app, as ``HH:MM:SS``."""
        await self._send(value.isoformat(timespec="seconds"))
