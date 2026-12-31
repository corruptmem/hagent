"""Area membership versus service target resolution (TASK-132)."""

from __future__ import annotations

from typing import Any

import pytest
from hagent_app.agents.definition import HAScope
from hagent_app.tools.registry import RegistrySnapshot, parse_snapshot
from hagent_app.tools.scope import (
    NOTHING,
    AgentScope,
    ScopeDeniedError,
    check_read,
    resolve_scope,
)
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


# ---------------------------------------------- read scope (TASK-133)


def _read_scope(scope: HAScope, reg: RegistrySnapshot) -> AgentScope:
    return AgentScope(resolve_scope(scope, reg), NOTHING, has_read=True)


def test_an_area_read_scope_keeps_the_target_rules() -> None:
    """TASK-133: a hidden or categorised member of a scoped area is not in
    the read scope. The scope never grows past the HA target rules."""
    reg = _snapshot()
    targets = HAScope(areas=("lounge",))
    scope = _read_scope(targets, reg)
    check_read(scope, ["sensor.lounge_temp", "climate.lounge"], reg, targets)
    for entity_id in ("sensor.lounge_hidden", "sensor.lounge_signal"):
        assert entity_id in reg.entities_in_areas(["lounge"])
        with pytest.raises(ScopeDeniedError) as err:
            check_read(scope, [entity_id], reg, targets)
        assert err.value.code == "out_of_scope"
        assert f"{entity_id}: hidden or with an entity category" in str(err.value)
        assert "by its entity ID" in str(err.value)
    # A device or label scope follows the same rules.
    by_device = HAScope(devices=(DEV_THERMO,))
    device = _read_scope(by_device, reg)
    with pytest.raises(ScopeDeniedError) as err:
        check_read(device, ["sensor.lounge_hidden"], reg, by_device)
    assert "by its entity ID" in str(err.value)


def test_snapshot_indexes_managed_entities() -> None:
    entities = [
        {"entity_id": f"sensor.output_{i}", "platform": "hagent", "unique_id": str(i)}
        for i in range(500)
    ]
    snapshot = parse_snapshot(
        entities=[
            *entities,
            {"entity_id": "sensor.other", "platform": "other", "unique_id": "0"},
        ],
        devices=[],
        areas=[],
        floors=[],
        labels=[],
        services={},
    )
    assert snapshot.own_entities == {str(i): f"sensor.output_{i}" for i in range(500)}
