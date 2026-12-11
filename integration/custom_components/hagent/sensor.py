"""The status, last-result, cost-today and run duration sensors of each
agent, the open pins sensor of a code agent (TASK-158), and the managed
output sensors (task-64)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    LAST_INVOCATION,
    LAST_TURN,
    MAX_PIN_TITLES,
    OUTPUTS_WITHHELD,
    PINS,
    STATE_MAX_CHARS,
)
from .entity import (
    HagentAgentEntity,
    HagentConfigEntry,
    HagentOutputEntity,
    ha_enum,
    setup_agent_platform,
    setup_output_platform,
    short,
)
from .runtime import HagentRuntime

# ``stopped`` is the state of a machine agent only (link revision 16).
STATUS_OPTIONS = ["idle", "running", "budget_spent", "off", "error", "stopped"]
# The harness of the agent does not run: the sensor has no state then.
STATUS_UNAVAILABLE = "unavailable"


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
            AgentDurationSensor(runtime, agent_id, LAST_INVOCATION),
        ]

    def turn_factory(runtime: HagentRuntime, agent_id: str) -> list[Entity]:
        return [
            AgentDurationSensor(runtime, agent_id, LAST_TURN),
            AgentPinsSensor(runtime, agent_id),
        ]

    setup_agent_platform(hass, entry, async_add_entities, "sensor", factory)
    # Only a code agent has conversation turns and pins. The snapshot of a
    # code agent holds ``blocked`` from revision 3 on, so an app before
    # revision 10 (11 for the pins) also gives these sensors, with the state
    # unknown (TASK-153, TASK-158).
    setup_agent_platform(
        hass,
        entry,
        async_add_entities,
        "turn_sensor",
        turn_factory,
        lambda agent: "blocked" in agent,
    )
    setup_output_platform(hass, entry, async_add_entities, "sensor", HagentOutputSensor)


class AgentStatusSensor(HagentAgentEntity, SensorEntity):
    """idle, running, budget spent, turned off, error or stopped."""

    _attr_translation_key = "status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATUS_OPTIONS

    def __init__(self, runtime: HagentRuntime, agent_id: str) -> None:
        super().__init__(runtime, agent_id, "status")

    @property
    def available(self) -> bool:
        """Not available while the app cannot run the agent (TASK-210.9)."""
        return super().available and self.agent.get("status") != STATUS_UNAVAILABLE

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


class AgentDurationSensor(HagentAgentEntity, SensorEntity):
    """The duration of the last run of the agent, in seconds (TASK-153).

    ``last_invocation``: the last invocation (a handler run of a code agent
    or a pipeline run). ``last_turn``: the last conversation turn of a code
    agent. The state is unknown before the first run and with an app before
    link revision 10. The state class ``measurement`` makes HA keep
    long-term statistics.
    """

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_suggested_display_precision = 2

    def __init__(self, runtime: HagentRuntime, agent_id: str, field: str) -> None:
        key = f"{field}_duration"
        super().__init__(runtime, agent_id, key)
        self._attr_translation_key = key
        self._field = field

    @property
    def _run(self) -> dict[str, Any]:
        run = self.agent.get(self._field)
        return run if isinstance(run, dict) else {}

    @property
    def native_value(self) -> float | None:
        """The duration of the last run."""
        value = self._run.get("duration_s")
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
        return float(value)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The kind, the end time, the status and the rolling figures."""
        run = self._run
        return {
            name: run.get(name)
            for name in (
                "kind",
                "status",
                "ended_at",
                "invocation_id",
                "count",
                "mean_s",
                "p95_s",
            )
            if name in run
        }


class AgentPinsSensor(HagentAgentEntity, SensorEntity):
    """The open pins of a code agent (TASK-158): chat messages that wait for
    a response of the operator. The state is the count. The attribute
    ``titles`` lists the titles, oldest first. The titles are text of the
    agent. The state is unknown with an app before link revision 11."""

    _attr_translation_key = "open_pins"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, runtime: HagentRuntime, agent_id: str) -> None:
        super().__init__(runtime, agent_id, "open_pins")

    @property
    def _pins(self) -> dict[str, Any]:
        pins = self.agent.get(PINS)
        return pins if isinstance(pins, dict) else {}

    @property
    def native_value(self) -> int | None:
        """The number of open pins."""
        value = self._pins.get("open")
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The titles of the open pins."""
        titles = self._pins.get("titles")
        if not isinstance(titles, list):
            return {}
        return {
            "titles": [short(str(t), STATE_MAX_CHARS) for t in titles[:MAX_PIN_TITLES]]
        }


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
        return ha_enum(SensorDeviceClass, (self.output or {}).get("device_class"))

    @property
    def state_class(self) -> SensorStateClass | None:
        """The state class of the output."""
        return ha_enum(SensorStateClass, (self.output or {}).get("state_class"))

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
