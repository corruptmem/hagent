"""The managed datetime inputs of agents (TASK-272)."""

from __future__ import annotations

from datetime import UTC, datetime

from homeassistant.components.datetime import DateTimeEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import HagentConfigEntry, HagentInputEntity, setup_input_platform
from .values import parse_datetime


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add an entity for each managed datetime input."""
    setup_input_platform(
        hass, entry, async_add_entities, "datetime", HagentInputDateTime
    )


class HagentInputDateTime(HagentInputEntity, DateTimeEntity):
    """A date with a time. Each change becomes an inbox item of the agent."""

    item_platform = "datetime"

    @property
    def native_value(self) -> datetime | None:
        """The value from the app, or ``None`` (unknown)."""
        return parse_datetime(self.input_value)

    async def async_set_value(self, value: datetime) -> None:
        """Send the new value to the app, in UTC."""
        await self._send(value.astimezone(UTC).isoformat(timespec="seconds"))
