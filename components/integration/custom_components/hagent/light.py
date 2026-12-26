"""The managed lights of agents (TASK-275): an input that HA controls.

The value of a light is an object. An action sends a patch with only the fields that
it sets, and the app makes one consistent value from it. HA changes each colour into a
color mode that the options of the agent name.

There is no read-only light: HA permits ``light.turn_on`` for each light.
"""

from __future__ import annotations

import math
from typing import Any

import probatio
from homeassistant.components.light import (
    DEFAULT_MAX_KELVIN,
    DEFAULT_MIN_KELVIN,
    EFFECT_OFF,
    ColorMode,
    LightEntity,
    LightEntityFeature,
    valid_supported_color_modes,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import HagentConfigEntry, HagentObjectInput, ha_enum, setup_input_platform
from .values import number, text, texts, whole

MAX_BYTE = 255
KELVIN_LIMITS = (1000, 40_000)
# The highest number of each part of a colour, by the field of the value. The lowest
# one is 0.
COLORS: dict[str, tuple[int, ...]] = {
    "hs_color": (360, 100),
    "xy_color": (1, 1),
    "rgb_color": (MAX_BYTE,) * 3,
    "rgbw_color": (MAX_BYTE,) * 4,
    "rgbww_color": (MAX_BYTE,) * 5,
}
# The names of these are the same in an action of HA and in the patch.
SAME_NAMES = ("brightness", *COLORS, "effect", "transition", "flash")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a light for each managed light input."""
    setup_input_platform(hass, entry, async_add_entities, "light", HagentInputLight)


def color(name: str, value: Any) -> tuple[Any, ...] | None:
    """The checked colour of the field ``name``, or ``None``."""
    highest = COLORS[name]
    if not isinstance(value, list) or len(value) != len(highest):
        return None
    parts = [number(v) for v in value]
    if any(
        p is None or not 0 <= p <= top for p, top in zip(parts, highest, strict=True)
    ):
        return None
    if name.startswith("rgb") and any(not isinstance(p, int) for p in parts):
        return None
    return tuple(parts)


class HagentInputLight(HagentObjectInput, LightEntity):
    """A light. Each change becomes an inbox item of the agent."""

    item_platform = "light"

    @property
    def supported_color_modes(self) -> set[ColorMode]:
        """The color modes of the options. A set that HA refuses counts as none:
        the light then only turns on and off."""
        found = {
            mode
            for name in texts(self.option("color_modes"))
            if (mode := ha_enum(ColorMode, name)) is not None
        }
        try:
            return valid_supported_color_modes(found)
        except probatio.Error:
            return {ColorMode.ONOFF}

    @property
    def supported_features(self) -> LightEntityFeature:
        """The controls that the options of the agent ask for."""
        found = LightEntityFeature(0)
        if self.effect_list:
            found |= LightEntityFeature.EFFECT
        if self.option("transition") is True:
            found |= LightEntityFeature.TRANSITION
        if self.option("flash") is True:
            found |= LightEntityFeature.FLASH
        return found

    @property
    def _kelvin_range(self) -> tuple[int, int]:
        low = whole(self.option("min_color_temp_kelvin"), *KELVIN_LIMITS)
        high = whole(self.option("max_color_temp_kelvin"), *KELVIN_LIMITS)
        if low is None or high is None or low >= high:
            return DEFAULT_MIN_KELVIN, DEFAULT_MAX_KELVIN
        return low, high

    @property
    def min_color_temp_kelvin(self) -> int:
        """The warmest white."""
        return self._kelvin_range[0]

    @property
    def max_color_temp_kelvin(self) -> int:
        """The coldest white."""
        return self._kelvin_range[1]

    @property
    def effect_list(self) -> list[str] | None:
        """The effects that HA offers."""
        return texts(self.option("effects")) or None

    @property
    def is_on(self) -> bool | None:
        """The state from the app."""
        on = self.field("on")
        return on if isinstance(on, bool) else None

    @property
    def brightness(self) -> int | None:
        """The brightness. While the light is off, it is the last one, and HA
        does not show it."""
        return whole(self.field("brightness"), 1, MAX_BYTE)

    @property
    def color_mode(self) -> ColorMode:
        """The color mode in use. HA refuses the state of a light that is on
        with no color mode."""
        modes = self.supported_color_modes
        mode = ha_enum(ColorMode, self.field("color_mode"))
        if mode in modes:
            return mode
        # The value names no mode: the light has only one, or nobody set a colour.
        # A colour temperature or a colour then shows as not known, and the
        # brightness stays. A light with ``white`` always has another mode too.
        return min(modes - {ColorMode.WHITE})

    @property
    def color_temp_kelvin(self) -> int | None:
        """The colour temperature."""
        return whole(self.field("color_temp_kelvin"), *KELVIN_LIMITS)

    @property
    def hs_color(self) -> tuple[float, float] | None:
        """The hue and the saturation."""
        return color("hs_color", self.field("hs_color"))

    @property
    def xy_color(self) -> tuple[float, float] | None:
        """The colour as CIE x and y."""
        return color("xy_color", self.field("xy_color"))

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Red, green and blue."""
        return color("rgb_color", self.field("rgb_color"))

    @property
    def rgbw_color(self) -> tuple[int, int, int, int] | None:
        """Red, green, blue and white."""
        return color("rgbw_color", self.field("rgbw_color"))

    @property
    def rgbww_color(self) -> tuple[int, int, int, int, int] | None:
        """Red, green, blue, cold white and warm white."""
        return color("rgbww_color", self.field("rgbww_color"))

    @property
    def effect(self) -> str | None:
        """The effect that runs. With no effect, it is ``off`` when the light has
        this effect: a scene leaves out ``None``, so it could not end an effect."""
        effect = text(self.field("effect"))
        if effect is None and EFFECT_OFF in (self.effect_list or ()):
            return EFFECT_OFF
        return effect

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on, with the fields of the action.

        HA already left out what the light does not support, and changed the
        colour into one of its color modes.
        """
        patch: dict[str, Any] = {"on": True}
        for name in SAME_NAMES:
            if (value := kwargs.get(name)) is not None:
                patch[name] = list(value) if isinstance(value, tuple) else value
        kelvin = kwargs.get("color_temp_kelvin")
        if kelvin is not None:
            # HA does not check the range, and a group sends one value to each
            # of its lights.
            low, high = self._kelvin_range
            patch["color_temp_kelvin"] = max(low, min(high, math.floor(kelvin)))
        if "rgbww_color" in patch:
            # HA 2026.10 makes it from a colour temperature with no check of the
            # range: one white is then below 0, and their sum is the brightness.
            *rgb, cold, warm = patch["rgbww_color"]
            whites = cold + warm
            cold = max(0, min(whites, cold))
            patch["rgbww_color"] = [*rgb, cold, whites - cold]
        if "white" in kwargs:
            # The value of ``white`` is the brightness. It is None for a light
            # with no known brightness.
            patch["color_mode"] = ColorMode.WHITE.value
            if kwargs["white"] is not None:
                patch["brightness"] = kwargs["white"]
        await self._send(patch)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off. The app keeps its brightness and its colour."""
        more = {k: kwargs[k] for k in ("transition", "flash") if k in kwargs}
        await self._send({"on": False, **more})
