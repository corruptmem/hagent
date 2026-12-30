"""The enabled switch of each agent, and the managed switch inputs of agents
(TASK-83, TASK-271)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import (
    HagentAgentEntity,
    HagentConfigEntry,
    HagentInputEntity,
    ha_enum,
    setup_agent_platform,
    setup_input_platform,
)
from .invoke import async_check_admin
from .link import LinkError
from .runtime import HagentRuntime


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the enabled switch of each agent."""

    def factory(runtime: HagentRuntime, agent_id: str) -> list[Entity]:
        return [AgentEnabledSwitch(runtime, agent_id)]

    setup_agent_platform(hass, entry, async_add_entities, "switch", factory)
    setup_input_platform(hass, entry, async_add_entities, "switch", HagentInputSwitch)


class AgentEnabledSwitch(HagentAgentEntity, SwitchEntity):
    """Turns the agent on or off in the app."""

    _attr_translation_key = "enabled"

    def __init__(self, runtime: HagentRuntime, agent_id: str) -> None:
        super().__init__(runtime, agent_id, "enabled")

    @property
    def is_on(self) -> bool | None:
        """True if the agent is on."""
        value = self.agent.get("enabled")
        return None if value is None else bool(value)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the agent on."""
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the agent off."""
        await self._set(False)

    async def _set(self, enabled: bool) -> None:
        # HA sets the context of the action on the entity before the action.
        await async_check_admin(self.hass, self._context)
        try:
            await self.runtime.set_enabled(self.agent_id, enabled)
        except LinkError as err:
            msg = f"hagent: {err}"
            raise HomeAssistantError(msg) from err


class HagentInputSwitch(HagentInputEntity, SwitchEntity):
    """A managed switch input. Each change becomes an inbox item of the
    agent."""

    item_platform = "switch"

    @property
    def is_on(self) -> bool | None:
        """The value from the app, or ``None`` (unknown)."""
        value = self.input_value
        return value if isinstance(value, bool) else None

    @property
    def device_class(self) -> SwitchDeviceClass | None:
        """The device class of the input."""
        return ha_enum(SwitchDeviceClass, (self.spec or {}).get("device_class"))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Send on to the app."""
        await self._send(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Send off to the app."""
        await self._send(False)
