"""The managed device trackers of agents (TASK-272).

A position is private data: no function here writes a value to the log.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import (
    HagentConfigEntry,
    HagentOutputEntity,
    ha_enum,
    setup_output_platform,
)
from .values import number, texts

MAX_LATITUDE = 90
MAX_LONGITUDE = 180


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a tracker for each managed device tracker output."""
    setup_output_platform(
        hass, entry, async_add_entities, "device_tracker", HagentOutputTracker
    )


class HagentOutputTracker(HagentOutputEntity, TrackerEntity):
    """The place of something that the agent follows.

    The base class of HA has no device and the category ``diagnostic``. The
    base class of the outputs replaces both: the tracker is on its device, and
    the agent sets the category. HA finds the zone of a position itself.
    """

    item_platform = "device_tracker"
    platform_attributes = frozenset(
        {
            "gps_accuracy",
            "in_zones",
            "latitude",
            "longitude",
            "source_type",
            "tracking_type",
        }
    )

    def _field(self, name: str) -> Any:
        value = self.output_value
        return value.get(name) if isinstance(value, dict) else None

    @property
    def source_type(self) -> SourceType:
        """The kind of the source of the position."""
        return ha_enum(SourceType, self.option("source_type")) or SourceType.GPS

    @property
    def in_zones(self) -> list[str] | None:
        """The zones that the agent gives, in place of a position.

        HA reads the radius of each one, so an entity that is no zone does not
        count. An empty list of the agent means away. When HA has none of the
        zones of the agent, the place is not known.
        """
        found = self._field("in_zones")
        if not isinstance(found, list):
            return None
        zones = [
            name
            for name in texts(found)
            if name.startswith("zone.")
            and (state := self.hass.states.get(name)) is not None
            and number(state.attributes.get("radius")) is not None
        ]
        return zones if zones or not found else None

    @property
    def _position(self) -> tuple[float, float] | None:
        latitude = number(self._field("latitude"))
        longitude = number(self._field("longitude"))
        if (
            latitude is None
            or longitude is None
            or abs(latitude) > MAX_LATITUDE
            or abs(longitude) > MAX_LONGITUDE
        ):
            return None
        return float(latitude), float(longitude)

    @property
    def latitude(self) -> float | None:
        """The latitude, only together with a longitude."""
        position = self._position
        return None if position is None else position[0]

    @property
    def longitude(self) -> float | None:
        """The longitude, only together with a latitude."""
        position = self._position
        return None if position is None else position[1]

    @property
    def location_accuracy(self) -> float:
        """The accuracy in metres. 0 when the agent gives none."""
        found = number(self._field("accuracy"))
        return float(found) if found is not None and found > 0 else 0.0
