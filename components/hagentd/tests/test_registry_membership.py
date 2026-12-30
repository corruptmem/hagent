"""Area membership versus service target resolution (TASK-132)."""

from __future__ import annotations

import asyncio
import itertools
import threading
from typing import Any

import pytest
from hagent_app.agents.definition import HAScope
from hagent_app.ha import HAClient
from hagent_app.tools import registry as registry_module
from hagent_app.tools.registry import HARegistry, RegistrySnapshot, parse_snapshot
from hagent_app.tools.scope import (
    NOTHING,
    AgentScope,
    ScopeDeniedError,
    check_read,
    resolve_scope,
)
from helpers.fake_ha import FakeHA
from helpers.home import AREAS, DEV_THERMO, DEVICES, ENTITIES, FLOORS, LABELS, services
from helpers.wait import WAIT_SECONDS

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


def test_the_entity_id_admits_a_hidden_entity() -> None:
    reg = _snapshot()
    targets = HAScope(areas=("lounge",), entities=("sensor.lounge_hidden",))
    scope = _read_scope(targets, reg)
    check_read(scope, ["sensor.lounge_hidden", "sensor.lounge_temp"], reg, targets)
    with pytest.raises(ScopeDeniedError):
        check_read(scope, ["sensor.lounge_signal"], reg, targets)


def test_a_plain_denial_has_no_target_rule_hint() -> None:
    reg = _snapshot()
    targets = HAScope(areas=("lounge",))
    scope = _read_scope(targets, reg)
    with pytest.raises(ScopeDeniedError) as err:
        check_read(scope, ["light.kitchen"], reg, targets)
    assert str(err.value).endswith("outside the read scope: light.kitchen")
    # A hidden entity outside each scoped target gets the plain denial: the
    # message tells nothing about entities outside the scope.
    assert reg.area_of("sensor.thermo_bedroom") == "bedroom"
    with pytest.raises(ScopeDeniedError) as err:
        check_read(scope, ["sensor.thermo_bedroom"], reg, targets)
    assert str(err.value).endswith("outside the read scope: sensor.thermo_bedroom")
    # Without the registry, the denial has no hint.
    with pytest.raises(ScopeDeniedError) as err:
        check_read(scope, ["sensor.lounge_hidden"])
    assert "entity category" not in str(err.value)


def test_the_entities_of_many_areas_are_the_sum_of_each_area() -> None:
    """TASK-188: one pass for all areas. For each area: its own entities, and
    those of its devices that have no area of their own."""
    reg = _snapshot()
    names = [*reg.areas, "no_such_area"]
    for count in range(len(names) + 1):
        for areas in itertools.combinations(names, count):
            expected = {
                e.entity_id
                for area in areas
                for e in reg.entities.values()
                if e.indirect_target and reg.area_of(e.entity_id) == area
            }
            assert reg.entities_of_areas(areas) == expected
    found = reg.entities_of_areas(["lounge"])
    assert "light.kitchen_spot" in found
    assert "sensor.lounge_hidden" not in found


async def test_the_load_parses_off_the_loop(
    fake_ha: FakeHA, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-188: the parse of a large registry stopped the event loop."""
    threads: list[int] = []

    def record(**lists: Any) -> RegistrySnapshot:
        threads.append(threading.get_ident())
        return parse_snapshot(**lists)

    monkeypatch.setattr(registry_module, "parse_snapshot", record)
    client = HAClient(fake_ha.url, fake_ha.token)
    registry = HARegistry(client)
    await registry.start()
    await client.start()
    try:
        await asyncio.wait_for(registry._loaded.wait(), WAIT_SECONDS)
    finally:
        await registry.stop()
        await client.stop()
    assert threads
    assert threading.get_ident() not in threads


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
