"""The managed climate inputs of agents (TASK-272).

The value of a climate input is an object. An action sends a patch with only
the fields that it sets, and the app keeps the other fields.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    DEFAULT_MAX_HUMIDITY,
    DEFAULT_MIN_HUMIDITY,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import (
    ATTR_TEMPERATURE,
    PRECISION_HALVES,
    PRECISION_TENTHS,
    PRECISION_WHOLE,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.unit_conversion import TemperatureConverter

from .entity import (
    HagentConfigEntry,
    HagentObjectInput,
    ha_enum,
    setup_input_platform,
)
from .values import number, texts

# The limits of HA for a climate entity that sets none, in °C.
DEFAULT_MIN_TEMP = 7.0
DEFAULT_MAX_TEMP = 35.0
PRECISIONS = (PRECISION_TENTHS, PRECISION_HALVES, PRECISION_WHOLE)
# The decimal digits of a temperature after a unit conversion.
TEMPERATURE_DIGITS = 2

# The fields of the patch, by the field of the HA action.
TEMPERATURES = {
    ATTR_TEMPERATURE: "target_temperature",
    ATTR_TARGET_TEMP_LOW: "target_temperature_low",
    ATTR_TARGET_TEMP_HIGH: "target_temperature_high",
}

# The names of the temperature properties before HA Core 2026.11.
OLD_NAMES = {
    "temperature_unit": "native_temperature_unit",
    "current_temperature": "native_current_temperature",
    "target_temperature": "native_target_temperature",
    "target_temperature_low": "native_target_temperature_low",
    "target_temperature_high": "native_target_temperature_high",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a climate entity for each managed climate input."""
    setup_input_platform(hass, entry, async_add_entities, "climate", HagentInputClimate)


class HagentInputClimate(HagentObjectInput, ClimateEntity):
    """A thermostat. Each change becomes an inbox item of the agent."""

    item_platform = "climate"

    @property
    def supported_features(self) -> ClimateEntityFeature:
        """The controls that the options of the agent ask for."""
        found = ClimateEntityFeature(0)
        target = self.option("target")
        if target in ("single", "both", None):
            found |= ClimateEntityFeature.TARGET_TEMPERATURE
        if target in ("range", "both"):
            found |= ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        if self.option("target_humidity") is True:
            found |= ClimateEntityFeature.TARGET_HUMIDITY
        for modes, feature in (
            (self.preset_modes, ClimateEntityFeature.PRESET_MODE),
            (self.fan_modes, ClimateEntityFeature.FAN_MODE),
            (self.swing_modes, ClimateEntityFeature.SWING_MODE),
            (self.swing_horizontal_modes, ClimateEntityFeature.SWING_HORIZONTAL_MODE),
        ):
            if modes:
                found |= feature
        if HVACMode.OFF in self.hvac_modes and len(self.hvac_modes) > 1:
            found |= ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
        return found

    # ------------------------------------------------------- temperature

    @property
    def native_temperature_unit(self) -> str:
        """The unit of each temperature of the agent."""
        if self.option("unit") == UnitOfTemperature.FAHRENHEIT:
            return UnitOfTemperature.FAHRENHEIT
        return UnitOfTemperature.CELSIUS

    @property
    def native_current_temperature(self) -> float | None:
        """The temperature that the agent reports."""
        return self._number("current_temperature")

    @property
    def native_target_temperature(self) -> float | None:
        """The target temperature."""
        return self._number("target_temperature")

    @property
    def native_target_temperature_low(self) -> float | None:
        """The low end of the target range."""
        return self._number("target_temperature_low")

    @property
    def native_target_temperature_high(self) -> float | None:
        """The high end of the target range."""
        return self._number("target_temperature_high")

    @property
    def target_temperature_step(self) -> float | None:
        """The step of a target temperature. HA does not convert it."""
        step = number(self.option("target_temp_step"))
        return float(step) if step is not None and step > 0 else None

    @property
    def precision(self) -> float:
        """The precision with which HA shows a temperature."""
        found = number(self.option("precision"))
        if found in PRECISIONS:
            return float(found)
        metric = self.hass.config.units.temperature_unit == UnitOfTemperature.CELSIUS
        return PRECISION_TENTHS if metric else PRECISION_WHOLE

    @property
    def min_temp(self) -> float:
        """The lowest target temperature."""
        return self._limit("min_temp", DEFAULT_MIN_TEMP)

    @property
    def max_temp(self) -> float:
        """The highest target temperature."""
        return self._limit("max_temp", DEFAULT_MAX_TEMP)

    def _limit(self, name: str, default: float) -> float:
        found = number(self.option(name))
        if found is not None:
            return float(found)
        return TemperatureConverter.convert(
            default, UnitOfTemperature.CELSIUS, self.native_temperature_unit
        )

    # ---------------------------------------------------------- humidity

    @property
    def current_humidity(self) -> float | None:
        """The humidity that the agent reports."""
        return self._number("current_humidity")

    @property
    def target_humidity(self) -> float | None:
        """The target humidity."""
        return self._number("target_humidity")

    @property
    def min_humidity(self) -> float:
        """The lowest target humidity."""
        found = number(self.option("min_humidity"))
        return DEFAULT_MIN_HUMIDITY if found is None else float(found)

    @property
    def max_humidity(self) -> float:
        """The highest target humidity."""
        found = number(self.option("max_humidity"))
        return DEFAULT_MAX_HUMIDITY if found is None else float(found)

    @property
    def target_humidity_step(self) -> int | None:
        """The step of the target humidity."""
        step = number(self.option("target_humidity_step"))
        return int(step) if step is not None and step >= 1 else None

    # ------------------------------------------------------------- modes

    @property
    def hvac_modes(self) -> list[HVACMode]:
        """The modes that HA offers."""
        found = (ha_enum(HVACMode, mode) for mode in texts(self.option("hvac_modes")))
        return [mode for mode in found if mode is not None]

    @property
    def hvac_mode(self) -> HVACMode | None:
        """The current mode."""
        return ha_enum(HVACMode, self.field("hvac_mode"))

    @property
    def hvac_action(self) -> HVACAction | None:
        """What the agent reports that the device does now."""
        return ha_enum(HVACAction, self.field("hvac_action"))

    @property
    def preset_modes(self) -> list[str] | None:
        """The presets that HA offers."""
        return texts(self.option("preset_modes")) or None

    @property
    def preset_mode(self) -> str | None:
        """The current preset."""
        return self._text("preset_mode")

    @property
    def fan_modes(self) -> list[str] | None:
        """The fan modes that HA offers."""
        return texts(self.option("fan_modes")) or None

    @property
    def fan_mode(self) -> str | None:
        """The current fan mode."""
        return self._text("fan_mode")

    @property
    def swing_modes(self) -> list[str] | None:
        """The swing modes that HA offers."""
        return texts(self.option("swing_modes")) or None

    @property
    def swing_mode(self) -> str | None:
        """The current swing mode."""
        return self._text("swing_mode")

    @property
    def swing_horizontal_modes(self) -> list[str] | None:
        """The horizontal swing modes that HA offers."""
        return texts(self.option("swing_horizontal_modes")) or None

    @property
    def swing_horizontal_mode(self) -> str | None:
        """The current horizontal swing mode."""
        return self._text("swing_horizontal_mode")

    # ----------------------------------------------------------- actions

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Send the target temperatures, and the mode if the action has one,
        in one patch. HA converted the temperatures to the unit of the
        agent.

        ``unit`` names that unit: the app refuses the command when the input
        has another unit by then (link revision 23)."""
        unit = self.native_temperature_unit
        patch: dict[str, Any] = {
            # The rounded value can be just outside the limits.
            name: min(
                max(round(float(kwargs[key]), TEMPERATURE_DIGITS), self.min_temp),
                self.max_temp,
            )
            for key, name in TEMPERATURES.items()
            if kwargs.get(key) is not None
        }
        mode = kwargs.get(ATTR_HVAC_MODE)
        if mode is not None:
            # HA checks the mode only in its own action for the mode.
            self._valid_mode_or_raise("hvac", mode, self.hvac_modes)
            patch["hvac_mode"] = str(mode)
        # A mode alone means the same in each unit.
        temperatures = not patch.keys().isdisjoint(TEMPERATURES.values())
        await self._send(patch, {"unit": unit} if temperatures else None)

    async def async_set_humidity(self, humidity: int) -> None:
        """Send the target humidity."""
        await self._send({"target_humidity": humidity})

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Send the mode."""
        await self._send({"hvac_mode": str(hvac_mode)})

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Send the preset."""
        await self._send({"preset_mode": preset_mode})

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Send the fan mode."""
        await self._send({"fan_mode": fan_mode})

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Send the swing mode."""
        await self._send({"swing_mode": swing_mode})

    async def async_set_swing_horizontal_mode(self, swing_horizontal_mode: str) -> None:
        """Send the horizontal swing mode."""
        await self._send({"swing_horizontal_mode": swing_horizontal_mode})

    async def async_turn_on(self) -> None:
        """Ask the app for the last mode that is not ``off``. HA would pick a
        mode itself."""
        await self._send({"on": True})

    async def async_turn_off(self) -> None:
        """Send the mode ``off``."""
        await self.async_set_hvac_mode(HVACMode.OFF)


if not hasattr(ClimateEntity, "native_temperature_unit"):
    # HA Core before 2026.11 reads the old names. A later HA Core reports a
    # class that has them.
    for _old, _native in OLD_NAMES.items():
        setattr(HagentInputClimate, _old, getattr(HagentInputClimate, _native))
