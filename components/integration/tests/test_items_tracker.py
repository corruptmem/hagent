"""The device tracker output (TASK-272).

These tests also run on HA Core 2026.11 (``tests/world.py``)."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from custom_components.hagent.const import DOMAIN
from homeassistant.const import STATE_UNKNOWN, EntityCategory
from homeassistant.helpers import device_registry as dr

from .world import GARBAGE, Json, World, item, problems, survives_garbage

PLACE = {"latitude": 10.12345, "longitude": 20.54321, "accuracy": 12}
VAN = item("van", "device_tracker", source_type="gps", value=PLACE)


def zones(world: World) -> None:
    for name, latitude, radius in (("home", 10.12345, 100), ("depot", 50.0, 200)):
        attributes = {
            "latitude": latitude,
            "longitude": 20.54321,
            "radius": radius,
            "passive": False,
            "friendly_name": name.title(),
        }
        world.hass.states.async_set(f"zone.{name}", "0", attributes)


async def test_a_bad_tracker_stops_no_entity(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    zones(world)
    await survives_garbage(world, caplog, "output", VAN)
    bad = [
        VAN | {"key": f"bad_{name}_{number}", "value": PLACE | {name: value}}
        for name in ("latitude", "longitude", "accuracy", "in_zones")
        for number, value in enumerate([*GARBAGE, 91, 181])
    ]
    await world.push(outputs=[*bad, VAN])
    for each in bad:
        world.state("output", "device_tracker", each["key"])
    assert problems(caplog) == []


async def test_a_zone_without_a_radius_does_not_count(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """HA reads the radius of each zone that a tracker names."""
    zones(world)
    world.hass.states.async_set("zone.nonsense", "0")
    names = ["zone.nonsense", "zone.home"]
    await world.push(outputs=[VAN | {"value": {"in_zones": names}}])
    state = world.state("output", "device_tracker", "van")
    assert state.state == "home"
    assert state.attributes["in_zones"] == ["zone.home"]
    assert problems(caplog) == []


async def test_a_tracker_shows_a_position(world: World) -> None:
    await world.push(outputs=[VAN])
    state = world.state("output", "device_tracker", "van")
    assert state.attributes["latitude"] == 10.12345
    assert state.attributes["longitude"] == 20.54321
    assert state.attributes["gps_accuracy"] == 12
    assert state.attributes["source_type"] == "gps"


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ({"in_zones": ["zone.home"]}, "home"),
        ({"in_zones": ["zone.depot"]}, "Depot"),
        ({"in_zones": []}, "not_home"),
        ({"in_zones": ["zone.gone"]}, STATE_UNKNOWN),
        ({"in_zones": ["zone.gone", "zone.depot"]}, "Depot"),
        ({"in_zones": ["sensor.a"]}, STATE_UNKNOWN),
        ({"latitude": 91, "longitude": 1}, STATE_UNKNOWN),
        ({"latitude": 9}, STATE_UNKNOWN),
        (None, STATE_UNKNOWN),
    ],
)
async def test_a_tracker_shows_its_zone(world: World, value: Any, shown: str) -> None:
    zones(world)
    await world.push(outputs=[VAN | {"value": value, "source_type": "router"}])
    state = world.state("output", "device_tracker", "van")
    assert state.state == shown
    assert state.attributes["source_type"] == "router"
    assert "latitude" not in state.attributes


async def test_a_tracker_is_on_its_device(world: World) -> None:
    """The base class of HA gives a tracker no device."""
    device = {"key": "car", "name": "Car"}
    on_car = item("car_place", "device_tracker", value=PLACE, device="car")
    marked = item("marked", "device_tracker", entity_category="diagnostic")
    await world.push(outputs=[VAN, on_car, marked], devices=[device])
    devices = dr.async_get(world.hass)
    entries: dict[str, Any] = {
        key: world.entry("output", "device_tracker", key)
        for key in ("van", "car_place", "marked")
    }
    agent = devices.async_get(entries["van"].device_id)
    car = devices.async_get(entries["car_place"].device_id)
    assert agent is not None
    assert car is not None
    assert (DOMAIN, "agent-1") in agent.identifiers
    assert car.name == "Car"
    assert isinstance(car, dr.DeviceEntry)
    assert car.via_device_id == agent.id
    assert entries["van"].entity_category is None
    assert entries["marked"].entity_category is EntityCategory.DIAGNOSTIC
    assert not any(entry.disabled for entry in entries.values())


async def test_an_attribute_does_not_replace_the_position(world: World) -> None:
    attributes: Json = {
        "latitude": 1,
        "gps_accuracy": 2,
        "in_zones": ["x"],
        "battery_level": 80,
    }
    await world.push(outputs=[VAN | {"attributes": attributes}])
    state = world.state("output", "device_tracker", "van")
    assert state.attributes["latitude"] == 10.12345
    assert state.attributes["gps_accuracy"] == 12
    assert state.attributes["in_zones"] == []
    assert state.attributes["battery_level"] == 80


async def test_no_log_of_the_integration_holds_a_position(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    await world.push(outputs=[VAN])
    await world.push(outputs=[VAN | {"value": PLACE | {"accuracy": "bad"}}])
    ours = [r for r in caplog.records if r.name.startswith("custom_components")]
    text = " ".join(r.getMessage() for r in ours)
    assert "10.123" not in text
    assert "20.543" not in text
