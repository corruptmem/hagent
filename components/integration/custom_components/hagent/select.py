"""The managed select inputs of agents (TASK-83, TASK-271)."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import HagentConfigEntry, HagentInputEntity, setup_input_platform


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a select for each managed select input."""
    setup_input_platform(hass, entry, async_add_entities, "select", HagentInputSelect)


class HagentInputSelect(HagentInputEntity, SelectEntity):
    """A select. Each change becomes an inbox item of the agent."""

    @property
    def options(self) -> list[str]:
        """The options of the input."""
        options = (self.spec or {}).get("options")
        return [str(o) for o in options] if isinstance(options, list) else []

    @property
    def current_option(self) -> str | None:
        """The value from the app, or ``None`` (unknown)."""
        value = self.input_value
        return value if isinstance(value, str) else None

    async def async_select_option(self, option: str) -> None:
        """Send the new option to the app."""
        await self._send(option)
