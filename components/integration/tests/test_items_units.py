"""A change of the unit of a sensor or a number (TASK-279).

The snapshots are those of the app: ``docs/link-unit-change.json``. A test of
the app proves that it sends exactly these. HA gets them live, and in a new
instance that has the entity registry of the old one. The entity shows no old
value with the new unit. A number command names its unit.

These tests also run on HA Core 2026.11 (``tests/world.py``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from tests_ha2611.harness import fresh_instance

from .world import World, item

FIXTURE = Path(__file__).resolve().parents[3] / "docs" / "link-unit-change.json"
ENTITIES = [("output", "sensor", "water"), ("input", "number", "target")]


def snapshot(name: str) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(FIXTURE.read_text())[name]
    return found


def record(hass: HomeAssistant) -> list[tuple[str, str]]:
    """The entity ID and the state of each state change from now on."""
    seen: list[tuple[str, str]] = []

    @callback
    def changed(event: Event[EventStateChangedData]) -> None:
        new = event.data["new_state"]
        if new is not None:
            seen.append((event.data["entity_id"], new.state))

    hass.bus.async_listen(EVENT_STATE_CHANGED, changed)
    return seen


def check_after(world: World, seen: list[tuple[str, str]]) -> None:
    for kind, platform, key in ENTITIES:
        entity_id = world.entry(kind, platform, key).entity_id
        assert world.state(kind, platform, key).state == STATE_UNKNOWN
        # HA wrote no other state after the change.
        assert {state for each, state in seen if each == entity_id} == {STATE_UNKNOWN}


async def test_a_new_unit_live(world: World) -> None:
    await world.hello(**snapshot("before"))
    for kind, platform, key in ENTITIES:
        assert float(world.state(kind, platform, key).state) == 20
    seen = record(world.hass)
    await world.push(**snapshot("after"))
    check_after(world, seen)


async def test_a_new_unit_after_a_restart(tmp_path: Path) -> None:
    async with fresh_instance(tmp_path) as old:
        await old.hello(**snapshot("before"))
        ids = [old.entry(*each).entity_id for each in ENTITIES]
    async with fresh_instance(tmp_path) as new:
        # The registry of the old instance, before the app says anything.
        entries = [new.entry(*each) for each in ENTITIES]
        assert [e.entity_id for e in entries] == ids
        assert [e.unit_of_measurement for e in entries] == ["°C", "°C"]
        seen = record(new.hass)
        await new.hello(**snapshot("after"))
        check_after(new, seen)


@pytest.mark.parametrize("unit", ["°C", None], ids=["unit", "no unit"])
async def test_a_number_command_names_its_unit(world: World, unit: str | None) -> None:
    await world.push(inputs=[item("t", "number", unit=unit, value=20)])
    [command] = await world.call("number", "set_value", "t", {"value": 21})
    assert (command["value"], command["unit"]) == (21, unit)


async def test_another_command_has_no_unit(world: World) -> None:
    await world.push(inputs=[item("t", "switch", value=False)])
    [command] = await world.call("switch", "turn_on", "t")
    assert "unit" not in command


@pytest.mark.parametrize(("kind", "platform"), [k[:2] for k in ENTITIES])
async def test_another_option_keeps_the_value(
    world: World, kind: str, platform: str
) -> None:
    good = item(
        "t", platform, unit="°C", device_class="temperature", min=0, max=50, value=20
    )
    field: Any = f"{kind}s"
    await world.push(**{field: [good]})
    await world.push(**{field: [good | {"name": "Other", "icon": "mdi:fire"}]})
    state = world.state(kind, platform, "t")
    assert float(state.state) == 20
    assert state.attributes["icon"] == "mdi:fire"


THERMOSTAT = item(
    "t",
    "climate",
    hvac_modes=["off", "heat", "heat_cool"],
    target="both",
    unit="°C",
    min_temp=5,
    max_temp=35,
    value={"hvac_mode": "heat_cool"},
)


@pytest.mark.parametrize(
    ("data", "patch"),
    [
        ({"temperature": 68}, {"target_temperature": 20.0}),
        (
            {"target_temp_low": 68, "target_temp_high": 77},
            {"target_temperature_low": 20.0, "target_temperature_high": 25.0},
        ),
    ],
    ids=["single", "range"],
)
async def test_a_temperature_command_names_its_unit(
    world: World, data: dict[str, Any], patch: dict[str, float]
) -> None:
    # The person uses °F. The command has the unit of the agent.
    world.hass.config.units = US_CUSTOMARY_SYSTEM
    await world.push(inputs=[THERMOSTAT])
    [command] = await world.call("climate", "set_temperature", "t", data)
    assert (command["value"], command["unit"]) == (patch, "°C")


async def test_a_mode_command_has_no_unit(world: World) -> None:
    await world.push(inputs=[THERMOSTAT])
    [command] = await world.call("climate", "set_hvac_mode", "t", {"hvac_mode": "heat"})
    assert "unit" not in command
