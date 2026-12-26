"""The managed event outputs of agents (TASK-272)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import (
    DoorbellEventType,
    EventDeviceClass,
    EventEntity,
    EventExtraStoredData,
)
from homeassistant.core import Context, HomeAssistant, State, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import (
    HagentConfigEntry,
    HagentOutputEntity,
    ha_enum,
    safe_attributes,
    setup_output_platform,
)
from .values import parse_datetime, text, texts


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add an event entity for each managed event output."""
    setup_output_platform(hass, entry, async_add_entities, "event", HagentOutputEvent)


class HagentOutputEvent(HagentOutputEntity, EventEntity):
    """An event of an agent.

    Only an ``output_event`` message fires it (``events.py``). The snapshot
    holds the last event: a new entity object shows it, so the last event stays
    after a restart of HA. Later snapshots do not change the state.
    """

    item_platform = "event"
    platform_attributes = frozenset({"event_type", "event_types"})

    @property
    def event_types(self) -> list[str]:
        """The types that the agent can fire."""
        return texts(self.option("event_types"))

    @property
    def device_class(self) -> EventDeviceClass | None:
        """The device class. HA wants the type ``ring`` for a doorbell."""
        found = ha_enum(EventDeviceClass, self.option("device_class"))
        if (
            found == EventDeviceClass.DOORBELL
            and DoorbellEventType.RING not in self.event_types
        ):
            return None
        return found

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """None: HA shows the attributes of the event that it fired."""
        return None

    async def async_get_last_state(self) -> State | None:
        """The last event of the snapshot, in place of the state that HA
        stored. HA stores no event for an entity that was unavailable, and it
        would give a new output the event of a deleted one."""
        fired = parse_datetime(self.option("value_at"))
        if fired is None or text(self.output_value) is None:
            return None
        return State(self.entity_id, fired.isoformat(timespec="milliseconds"))

    async def async_get_last_event_data(self) -> EventExtraStoredData | None:
        """The type and the attributes of the last event of the snapshot."""
        return EventExtraStoredData(
            text(self.output_value),
            safe_attributes(self.option("attributes"), self.platform_attributes),
        )

    async def async_added_to_hass(self) -> None:
        """Take the events of the output from now on."""
        await super().async_added_to_hass()
        events = self.runtime.events
        self.async_on_remove(events.add_target(self.item_unique_id, self))
        # HA writes the first state after this method, and an event must
        # change that state.
        self.hass.loop.call_soon(events.flush, self.item_unique_id)

    @property
    def ready(self) -> bool:
        """True if a state write would show an event."""
        return self.available

    @callback
    def fire(self, event_type: str, attributes: Any, context_id: str | None) -> bool:
        """Fire one event. False for a type that the output does not have."""
        if event_type not in self.event_types:
            return False
        self.async_set_context(Context(id=context_id))
        self._trigger_event(
            event_type, safe_attributes(attributes, self.platform_attributes)
        )
        self.async_write_ha_state()
        return True

    def _before_write(self) -> None:
        """Keep the context: a snapshot is no event."""

    def _after_write(self) -> None:
        super()._after_write()
        self.runtime.events.flush(self.item_unique_id)

    @callback
    def _async_connection(self, _connected: bool) -> None:
        super()._async_connection(_connected)
        self.runtime.events.flush(self.item_unique_id)
