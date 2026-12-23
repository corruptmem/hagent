"""The declared text inputs of code agents (TASK-83)."""

from __future__ import annotations

from homeassistant.components.text import TextEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import STATE_MAX_CHARS
from .entity import HagentConfigEntry, HagentInputEntity, setup_input_platform


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a text for each declared text input."""
    setup_input_platform(hass, entry, async_add_entities, "text", HagentInputText)


def _length(value: object, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(0, min(value, STATE_MAX_CHARS))


class HagentInputText(HagentInputEntity, TextEntity):
    """A text. Each change starts one invocation of the agent code."""

    @property
    def native_value(self) -> str | None:
        """The value from the app, or ``None`` (unknown)."""
        value = self.input_value
        return value if isinstance(value, str) else None

    @property
    def native_min(self) -> int:
        """The fewest characters."""
        return _length((self.spec or {}).get("min"), 0)

    @property
    def native_max(self) -> int:
        """The most characters."""
        return _length((self.spec or {}).get("max"), STATE_MAX_CHARS)

    async def async_set_value(self, value: str) -> None:
        """Send the new text to the app."""
        await self._send(value)
