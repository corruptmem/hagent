"""The managed text inputs of agents (TASK-83, TASK-271)."""

from __future__ import annotations

import re

from homeassistant.components.text import TextEntity, TextMode
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import STATE_MAX_CHARS
from .entity import HagentConfigEntry, HagentInputEntity, ha_enum, setup_input_platform
from .values import safe_pattern


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a text for each managed text input."""
    setup_input_platform(hass, entry, async_add_entities, "text", HagentInputText)


def _length(value: object, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(0, min(value, STATE_MAX_CHARS))


class HagentInputText(HagentInputEntity, TextEntity):
    """A text. Each change becomes an inbox item of the agent."""

    item_platform = "text"

    @property
    def native_value(self) -> str | None:
        """The value from the app, or ``None`` (unknown).

        HA raises for a value that does not fit the limits or the pattern,
        and its message holds the value. That message goes to the log, and
        the value can be a password.
        """
        value = self.input_value
        if not isinstance(value, str) or not self.min <= len(value) <= self.max:
            return None
        pattern = self.pattern
        if pattern is not None and re.fullmatch(pattern, value) is None:
            return None
        return value

    @property
    def native_min(self) -> int:
        """The fewest characters."""
        return _length(self.option("min"), 0)

    @property
    def native_max(self) -> int:
        """The most characters."""
        return _length(self.option("max"), STATE_MAX_CHARS)

    @property
    def mode(self) -> TextMode:
        """``password`` makes HA hide the value in its text field. The state
        and the history of HA still hold it."""
        return ha_enum(TextMode, self.option("mode")) or TextMode.TEXT

    @property
    def pattern(self) -> str | None:
        """The pattern of the value, if it is in the restricted grammar."""
        return safe_pattern(self.option("pattern"))

    async def async_set_value(self, value: str) -> None:
        """Send the new text to the app.

        HA matches only the start of the value with the pattern. The app and
        the browser need a match of the full value. The error does not name
        the value, because it can be a password.
        """
        pattern = self.pattern
        if pattern is not None and re.fullmatch(pattern, value) is None:
            msg = f"hagent: the value must match the full pattern {pattern}"
            raise ServiceValidationError(msg)
        await self._send(value)
