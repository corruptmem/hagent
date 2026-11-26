"""The status, last-result and cost-today sensors of each agent, and the
managed output sensors (task-64)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import OUTPUTS_WITHHELD, STATE_MAX_CHARS
from .entity import (
    HagentAgentEntity,
    HagentConfigEntry,
    HagentOutputEntity,
    setup_agent_platform,
    setup_output_platform,
    short,
)
from .runtime import HagentRuntime

STATUS_OPTIONS = ["idle", "running", "budget_spent", "off", "error"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors of each agent."""

    def factory(runtime: HagentRuntime, agent_id: str) -> list[Entity]:
        return [
            AgentStatusSensor(runtime, agent_id),
            AgentLastResultSensor(runtime, agent_id),
            AgentCostSensor(runtime, agent_id),
        ]

    setup_agent_platform(hass, entry, async_add_entities, "sensor", factory)
    setup_output_platform(hass, entry, async_add_entities, "sensor", HagentOutputSensor)


class AgentStatusSensor(HagentAgentEntity, SensorEntity):
    """idle, running, budget spent, turned off or error."""

    _attr_translation_key = "status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATUS_OPTIONS

    def __init__(self, runtime: HagentRuntime, agent_id: str) -> None:
        super().__init__(runtime, agent_id, "status")

    @property
    def native_value(self) -> str | None:
        """The status from the app."""
        status = self.agent.get("status")
        return status if status in STATUS_OPTIONS else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The number of running invocations and the definition version.

        ``outputs_withheld`` is true while the app leaves out the managed
        outputs of the agent for their size (review R2).
        """
        attributes: dict[str, Any] = {
            "running": self.agent.get("running", 0),
            "version": self.agent.get("version"),
        }
        if self.agent.get(OUTPUTS_WITHHELD):
            attributes[OUTPUTS_WITHHELD] = True
        return attributes


class AgentLastResultSensor(HagentAgentEntity, SensorEntity):
    """The last result. The state is short; the attributes hold the result."""

    _attr_translation_key = "last_result"

    def __init__(self, runtime: HagentRuntime, agent_id: str) -> None:
        super().__init__(runtime, agent_id, "last_result")

    @property
    def native_value(self) -> str | None:
        """The result text, cut to the HA state limit."""
        last = self.agent.get("last_result") or {}
        if not last:
            return None
        if last.get("status") in {"error", "cancelled"}:
            error = last.get("error") or {}
            return short(f"error: {error.get('code', last.get('status'))}", 255)
        return short(last.get("result"), STATE_MAX_CHARS)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The full last result object from the app."""
        return dict(self.agent.get("last_result") or {})


class AgentCostSensor(HagentAgentEntity, SensorEntity):
    """The cost of the agent today, in USD."""

    _attr_translation_key = "cost_today"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "USD"
    _attr_suggested_display_precision = 4

    def __init__(self, runtime: HagentRuntime, agent_id: str) -> None:
        super().__init__(runtime, agent_id, "cost_today")

    @property
    def native_value(self) -> float | None:
        """The spend of today."""
        value = self.agent.get("cost_today_usd")
        return None if value is None else float(value)


def _enum[T](kind: type[T], value: Any) -> T | None:
    """``kind(value)``, or ``None`` for a value that this HA Core lacks."""
    if value is None:
        return None
    try:
        return kind(value)  # type: ignore[call-arg]
    except ValueError:
        return None


class HagentOutputSensor(HagentOutputEntity, SensorEntity):
    """A managed output sensor: numeric, text or enum.

    The app database holds the value. The entity exists only after the
    first agent snapshot, so it never needs an HA restore. A restore could
    show the value of a deleted output with the same entity ID (review L2).
    """

    @property
    def native_value(self) -> Any:
        """The app value, or ``None`` (unknown) before the first value."""
        output = self.output
        if output is not None and output.get("value_at") is not None:
            value = output.get("value")
            if isinstance(value, str):
                return short(value, STATE_MAX_CHARS)
            return value
        return None

    @property
    def device_class(self) -> SensorDeviceClass | None:
        """The device class of the output."""
        return _enum(SensorDeviceClass, (self.output or {}).get("device_class"))

    @property
    def state_class(self) -> SensorStateClass | None:
        """The state class of the output."""
        return _enum(SensorStateClass, (self.output or {}).get("state_class"))

    @property
    def native_unit_of_measurement(self) -> str | None:
        """The unit of the output."""
        unit = (self.output or {}).get("unit")
        return str(unit) if unit else None

    @property
    def options(self) -> list[str] | None:
        """The options of an enum output."""
        options = (self.output or {}).get("options")
        return [str(o) for o in options] if isinstance(options, list) else None
