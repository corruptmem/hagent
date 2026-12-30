"""The status, last-result, cost-today and run duration sensors of each
agent, the open pins sensor of a code agent (TASK-158), and the managed
output sensors (task-64)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from homeassistant.components.sensor import (
    NON_NUMERIC_DEVICE_CLASSES,
    STATE_CLASS_UNITS,
    UNIT_CONVERTERS,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .const import (
    COST_DAY_START,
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
from .values import number, parse_date, parse_datetime, text, texts, whole

# ``stopped`` is the state of a machine agent only (link revision 16).
STATUS_OPTIONS = ["idle", "running", "budget_spent", "off", "error", "stopped"]
# The harness of the agent does not run: the sensor has no state then.
STATUS_UNAVAILABLE = "unavailable"
# The device classes whose value is a time with an offset.
TIME_CLASSES = {SensorDeviceClass.TIMESTAMP, SensorDeviceClass.UPTIME}
MAX_PRECISION = 15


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


class AgentCostSensor(HagentAgentEntity, RestoreEntity, SensorEntity):
    """The cost of the agent today, in USD.

    ``last_reset`` is the start of the budget day. HA then starts a new cycle
    each day, and the sum of its statistics grows by the spend of the day.

    HA also takes the first ``last_reset`` after a state without one for a new
    cycle, and adds the whole value of the day again. So a day never gets a
    ``last_reset`` after it showed a value without one: the sensor waits for the
    next budget day. HA keeps the day of the last value over a restart. Without
    it (a new entity, or an older integration ran in between), an older value of
    this day can be there, so the sensor waits too.
    """

    _attr_translation_key = "cost_today"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "USD"
    _attr_suggested_display_precision = 4

    def __init__(self, runtime: HagentRuntime, agent_id: str) -> None:
        super().__init__(runtime, agent_id, "cost_today")
        # The start of the budget day of the last value, and whether that day has
        # a ``last_reset``. For a value with no day, the time of the value.
        self._day = dt_util.utcnow()
        self._has_reset = False

    @property
    def native_value(self) -> float | None:
        """The spend of today."""
        value = self.agent.get("cost_today_usd")
        return None if value is None else float(value)

    @property
    def last_reset(self) -> datetime | None:
        """The start of the budget day, if the whole day has it."""
        return self._day if self._has_reset else None

    @property
    def extra_restore_state_data(self) -> RestoredExtraData:
        """The day of the last value, for the next start of HA."""
        return RestoredExtraData(
            {"day": self._day.isoformat(), "has_reset": self._has_reset}
        )

    async def async_added_to_hass(self) -> None:
        """Take the day of the last value before HA writes the first state."""
        stored = await self.async_get_last_extra_data()
        found = {} if stored is None else stored.as_dict()
        day = parse_datetime(found.get("day"))
        if day is not None:
            self._day, self._has_reset = day, found.get("has_reset") is True
        self._follow_day()
        await super().async_added_to_hass()

    @callback
    def _async_changed(self, _agent_id: str | None = None) -> None:
        self._follow_day()
        super()._async_changed(_agent_id)

    def _follow_day(self) -> None:
        """Take the budget day of a new value."""
        if not self.available or self.native_value is None:
            return
        start = parse_datetime(self.agent.get(COST_DAY_START))
        if start is None:
            # An app before revision 24.
            self._day, self._has_reset = dt_util.utcnow(), False
        elif start > self._day:
            self._day, self._has_reset = start, True
        elif start < self._day:
            self._has_reset = False

    def _source(self) -> Any:
        return (super()._source(), self.last_reset)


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
    """A managed output sensor: numeric, text, enum, date or time.

    The app database holds the value. The entity exists only after the
    first agent snapshot, so it never needs an HA restore. A restore could
    show the value of a deleted output with the same entity ID (review L2).

    HA raises from the state write for a value or an option that does not fit
    the others. Each property therefore gives ``None`` for such a value.
    """

    item_platform = "sensor"
    _precision: int | None = None

    @property
    def native_value(self) -> StateType | date | datetime:
        """The app value, or ``None`` (unknown) before the first value."""
        value = self.output_value
        device_class = self.device_class
        if device_class is SensorDeviceClass.DATE:
            return parse_date(value)
        if device_class in TIME_CLASSES:
            return parse_datetime(value)
        if device_class is SensorDeviceClass.ENUM:
            options = self.options
            known = isinstance(value, str) and (not options or value in options)
            return short(value, STATE_MAX_CHARS) if known else None
        if (
            device_class is not None
            or self.state_class is not None
            or self.native_unit_of_measurement is not None
            or self.suggested_display_precision is not None
        ):
            return _numeric(value)
        if isinstance(value, str):
            return short(value, STATE_MAX_CHARS)
        return str(value) if isinstance(value, bool) else number(value)

    @property
    def device_class(self) -> SensorDeviceClass | None:
        """The device class of the output."""
        return ha_enum(SensorDeviceClass, self.option("device_class"))

    @property
    def _is_text(self) -> bool:
        """True for a device class whose value is not a number."""
        return self.device_class in NON_NUMERIC_DEVICE_CLASSES

    @property
    def state_class(self) -> SensorStateClass | None:
        """The state class of the output, if HA permits it with the unit."""
        found = ha_enum(SensorStateClass, self.option("state_class"))
        if found is None or self._is_text:
            return None
        units = STATE_CLASS_UNITS.get(found)
        if units is not None and self.native_unit_of_measurement not in units:
            return None
        return found

    @property
    def native_unit_of_measurement(self) -> str | None:
        """The unit of the output. A date, a time and an enum have none."""
        return None if self._is_text else text(self.option("unit"))

    @property
    def suggested_unit_of_measurement(self) -> str | None:
        """The unit that HA shows, if HA can convert the unit to it. HA reads
        this only when it registers the entity for the first time."""
        found = text(self.option("suggested_unit"))
        unit = self.native_unit_of_measurement
        if found is None or found == unit:
            return found
        converter = UNIT_CONVERTERS.get(self.device_class)
        if converter is None or not {unit, found} <= converter.VALID_UNITS:
            return None
        return found

    @property
    def suggested_display_precision(self) -> int | None:
        """The number of decimal digits that HA shows."""
        if self._is_text:
            return None
        return whole(self.option("suggested_display_precision"), 0, MAX_PRECISION)

    @property
    def last_reset(self) -> datetime | None:
        """The start of the period of a total."""
        if self.state_class is not SensorStateClass.TOTAL or not self.has_value:
            return None
        return parse_datetime(self.option("last_reset"))

    @property
    def options(self) -> list[str] | None:
        """The options of an enum output."""
        if self.device_class is not SensorDeviceClass.ENUM:
            return None
        return texts(self.option("options")) or None

    def _after_write(self) -> None:
        """HA stores the precision when it adds the entity. A later change of
        the option needs an update of the registry."""
        super()._after_write()
        entry = self.registry_entry
        if entry is None or self.item is None:
            return
        precision = self.suggested_display_precision
        if precision != self._precision:
            self._precision = precision
            # HA has no public method for it.
            update = getattr(self, "_update_suggested_precision", None)
            if update is not None:
                update()

    def _sync_value_at(self) -> None:
        super()._sync_value_at()
        self._precision = self.suggested_display_precision


def _numeric(value: Any) -> int | float | None:
    """The number of a value of a numeric sensor. A text with a number
    counts, as in HA."""
    if isinstance(value, str) and len(value) <= STATE_MAX_CHARS:
        try:
            return number(float(value) if "." in value or "e" in value else int(value))
        except ValueError:
            return None
    return number(value)
