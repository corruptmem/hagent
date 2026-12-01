"""The declared button inputs of code agents (TASK-83)."""

from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import HagentConfigEntry, HagentInputEntity, ha_enum, setup_input_platform


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a button for each declared button input."""
    setup_input_platform(hass, entry, async_add_entities, "button", HagentInputButton)


class HagentInputButton(HagentInputEntity, ButtonEntity):
    """A button. Each press starts one invocation of the agent code."""

    @property
    def device_class(self) -> ButtonDeviceClass | None:
        """The device class of the input."""
        return ha_enum(ButtonDeviceClass, (self.spec or {}).get("device_class"))

    async def async_press(self) -> None:
        """Send the press to the app."""
        await self._send(None)
