"""The device tracker output (TASK-272).

These tests also run on HA Core 2026.11 (``tests/world.py``)."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from homeassistant.const import STATE_UNKNOWN

from .world import GARBAGE, World, item, problems, survives_garbage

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
