"""Area membership versus service target resolution (TASK-132)."""

from __future__ import annotations

from typing import Any

from hagent_app.tools.registry import RegistrySnapshot, parse_snapshot
from helpers.home import AREAS, DEV_THERMO, DEVICES, ENTITIES, FLOORS, LABELS, services

# Extra entities of the thermostat device. The device is in ``lounge``.
EXTRA: list[dict[str, Any]] = [
    {
        "entity_id": "sensor.lounge_hidden",
        "device_id": DEV_THERMO,
        "hidden_by": "integration",
    },
    {
        "entity_id": "sensor.lounge_disabled",
        "device_id": DEV_THERMO,
        "disabled_by": "user",
    },
    {
        "entity_id": "sensor.lounge_signal",
        "device_id": DEV_THERMO,
        "entity_category": "diagnostic",
    },
    {
        "entity_id": "sensor.thermo_bedroom",
        "device_id": DEV_THERMO,
        "area_id": "bedroom",
        "hidden_by": "user",
    },
]


def _snapshot() -> RegistrySnapshot:
    entities = [
        {"hidden_by": None, "disabled_by": None, "entity_category": None, **e}
        for e in [*ENTITIES, *EXTRA]
    ]
    return parse_snapshot(
        entities=entities,
        devices=DEVICES,
        areas=AREAS,
        floors=FLOORS,
        labels=LABELS,
        services=services(),
    )


def test_area_of_uses_the_entity_area_else_the_device_area() -> None:
    reg = _snapshot()
    assert reg.area_of("sensor.lounge_hidden") == "lounge"
    assert reg.area_of("light.kitchen") == "kitchen"
    # The entity area wins over the device area.
    assert reg.area_of("light.kitchen_spot") == "lounge"
    assert reg.area_of("sensor.thermo_bedroom") == "bedroom"
    assert reg.area_of("light.hall") is None
    assert reg.area_of("sensor.unknown") is None


def test_membership_includes_hidden_entities_but_not_disabled_ones() -> None:
    reg = _snapshot()
    lounge = reg.entities_in_areas(["lounge"])
    assert lounge == {
        "climate.lounge",
        "sensor.lounge_temp",
        "sensor.lounge_hidden",
        "sensor.lounge_signal",
        "light.kitchen_spot",
        "light.lounge",
        "media_player.lounge",
    }
    # An entity with its own area in another room is not in the device area.
    assert "sensor.thermo_bedroom" not in lounge
    assert "sensor.thermo_bedroom" in reg.entities_in_areas(["bedroom"])
    assert "sensor.lounge_disabled" not in reg.entities_in_areas(["lounge", "bedroom"])
    # A config entity of a device is a member of the device area.
    assert "number.kitchen_level" in reg.entities_in_areas(["kitchen"])


def test_service_target_resolution_is_unchanged() -> None:
    reg = _snapshot()
    # HA target rules: no hidden, disabled or categorised entities.
    assert reg.entities_of_areas(["lounge"]) == {
        "climate.lounge",
        "sensor.lounge_temp",
        "light.kitchen_spot",
        "light.lounge",
        "media_player.lounge",
    }
    assert reg.entities_of_devices([DEV_THERMO]) == {
        "climate.lounge",
        "sensor.lounge_temp",
    }
    assert reg.entities_of_areas(["bedroom"]) == {"light.bedroom"}
