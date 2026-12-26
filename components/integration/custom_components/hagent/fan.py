"""The managed fans of agents (TASK-272): an input that HA controls, and an
output that HA only shows.

The value of a fan is an object. An action sends a patch with only the fields
that it sets, and the app makes one consistent value from it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.fan import (
    DIRECTION_FORWARD,
    DIRECTION_REVERSE,
    FanEntity,
    FanEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import (
    HagentConfigEntry,
    HagentObjectInput,
    HagentOutputEntity,
    setup_input_platform,
    setup_output_platform,
)
from .values import text, texts, whole

MAX_PERCENTAGE = 100
DIRECTIONS = (DIRECTION_FORWARD, DIRECTION_REVERSE)
# The fields of the value that HA shows as attributes.
FIELDS = ("percentage", "preset_mode", "oscillating", "direction")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a fan for each managed fan input and fan output."""
    setup_input_platform(hass, entry, async_add_entities, "fan", HagentInputFan)
    setup_output_platform(hass, entry, async_add_entities, "fan", HagentOutputFan)


def fan_state(value: Any) -> dict[str, Any]:
    """The checked fields of a fan value. A bad field is ``None``."""
    found: Mapping[str, Any] = value if isinstance(value, dict) else {}
    on, oscillating = found.get("on"), found.get("oscillating")
    direction = found.get("direction")
    return {
        "on": on if isinstance(on, bool) else None,
        "percentage": whole(found.get("percentage"), 0, MAX_PERCENTAGE),
        "preset_mode": text(found.get("preset_mode")),
        "oscillating": oscillating if isinstance(oscillating, bool) else None,
        "direction": direction if direction in DIRECTIONS else None,
    }


class HagentInputFan(HagentObjectInput, FanEntity):
    """A fan. Each change becomes an inbox item of the agent."""

    item_platform = "fan"

    @property
    def supported_features(self) -> FanEntityFeature:
        """The controls that the options of the agent ask for."""
        found = FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF
        if self._speeds is not None:
            found |= FanEntityFeature.SET_SPEED
        if self.preset_modes:
            found |= FanEntityFeature.PRESET_MODE
        if self.option("oscillate") is True:
            found |= FanEntityFeature.OSCILLATE
        if self.option("direction") is True:
            found |= FanEntityFeature.DIRECTION
        return found

    @property
    def _speeds(self) -> int | None:
        return whole(self.option("speed_count"), 1, MAX_PERCENTAGE)

    @property
    def speed_count(self) -> int:
        """The number of speeds."""
        return self._speeds or MAX_PERCENTAGE

    @property
    def is_on(self) -> bool | None:
        """The state from the app. HA would derive it from the speed, but a
        fan can have no speed."""
        found: bool | None = fan_state(self.input_value)["on"]
        return found

    @property
    def percentage(self) -> int | None:
        """The speed."""
        found: int | None = fan_state(self.input_value)["percentage"]
        return found

    @property
    def preset_modes(self) -> list[str] | None:
        """The presets that HA offers."""
        return texts(self.option("preset_modes")) or None

    @property
    def preset_mode(self) -> str | None:
        """The current preset."""
        found: str | None = fan_state(self.input_value)["preset_mode"]
        return found

    @property
    def oscillating(self) -> bool | None:
        """True while the fan oscillates."""
        found: bool | None = fan_state(self.input_value)["oscillating"]
        return found

    @property
    def current_direction(self) -> str | None:
        """``forward`` or ``reverse``."""
        found: str | None = fan_state(self.input_value)["direction"]
        return found

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn the fan on, with a speed or a preset if the action has one.

        A preset clears the speed in the app, so an action with both sends
        only the preset. HA accepts both fields for each fan: a field that
        the fan does not support counts as not given.
        """
        if self._speeds is None:
            percentage = None
        if preset_mode is not None:
            await self._send({"on": True, "preset_mode": preset_mode})
        elif percentage == 0:
            await self.async_turn_off()
        elif percentage is not None:
            await self._send({"on": True, "percentage": percentage})
        else:
            await self._send({"on": True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the fan off."""
        await self._send({"on": False})

    async def async_set_percentage(self, percentage: int) -> None:
        """Send the speed. 0 turns the fan off."""
        if percentage == 0:
            await self.async_turn_off()
        else:
            await self._send({"percentage": percentage})

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Send the preset."""
        await self._send({"preset_mode": preset_mode})

    async def async_oscillate(self, oscillating: bool) -> None:
        """Send the oscillation."""
        await self._send({"oscillating": oscillating})

    async def async_set_direction(self, direction: str) -> None:
        """Send the direction. HA accepts each text."""
        if direction not in DIRECTIONS:
            msg = f"hagent: the direction must be one of {', '.join(DIRECTIONS)}"
            raise ServiceValidationError(msg)
        await self._send({"direction": direction})


class HagentOutputFan(HagentOutputEntity, FanEntity):
    """A fan that HA only shows. It has no feature flag, so HA offers no
    control, and HA then leaves the speed and the other fields out of the
    state. The entity gives them as extra attributes."""

    item_platform = "fan"
    platform_attributes = frozenset({*FIELDS, "percentage_step", "preset_modes"})
    _attr_supported_features = FanEntityFeature(0)

    @property
    def is_on(self) -> bool | None:
        """The state from the app."""
        found: bool | None = fan_state(self.output_value)["on"]
        return found

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The attributes of the agent, and the fields of the value that are
        not null."""
        state = fan_state(self.output_value)
        shown = {name: state[name] for name in FIELDS if state[name] is not None}
        return {**(super().extra_state_attributes or {}), **shown} or None
