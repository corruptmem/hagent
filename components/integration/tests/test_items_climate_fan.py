"""The climate and fan inputs, and the read-only fan output (TASK-272).

These tests also run on HA Core 2026.11 (``tests/world.py``)."""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import logging
from typing import Any

import pytest
from custom_components.hagent import PLATFORMS
from homeassistant.const import STATE_UNKNOWN
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from .world import (
    Json,
    World,
    item,
    problems,
    survives_garbage,
    timing_warning,
)

CLIMATE = item(
    "hall",
    "climate",
    hvac_modes=["off", "heat", "heat_cool"],
    min_temp=10,
    max_temp=30,
    target_temp_step=0.5,
    precision=0.1,
    unit="°C",
    target="both",
    min_humidity=20,
    max_humidity=70,
    target_humidity_step=5,
    target_humidity=True,
    preset_modes=["eco", "home"],
    fan_modes=["auto", "low"],
    swing_modes=["on", "off"],
    swing_horizontal_modes=["left", "right"],
    value={
        "hvac_mode": "heat",
        "target_temperature": 20.5,
        "target_temperature_low": 18,
        "target_temperature_high": 24,
        "target_humidity": 50,
        "preset_mode": "eco",
        "fan_mode": "auto",
        "swing_mode": "off",
        "swing_horizontal_mode": "left",
        "current_temperature": 19.2,
        "current_humidity": 48,
        "hvac_action": "heating",
    },
)
FAN = item(
    "loft",
    "fan",
    speed_count=4,
    preset_modes=["auto", "sleep"],
    oscillate=True,
    direction=True,
    value={
        "on": True,
        "percentage": 50,
        "preset_mode": None,
        "oscillating": False,
        "direction": "forward",
    },
)
SHOWN = item("loft", "fan", value=FAN["value"], attributes={"percentage": 7, "a": 1})


@pytest.mark.parametrize(
    ("kind", "good"),
    [("input", CLIMATE), ("input", FAN), ("output", SHOWN)],
    ids=["climate", "fan", "fan-output"],
)
async def test_a_bad_climate_or_fan_stops_no_entity(
    world: World, caplog: pytest.LogCaptureFixture, kind: str, good: Json
) -> None:
    await survives_garbage(world, caplog, kind, good)


async def test_a_slow_host_is_no_problem(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """``asyncio`` warns about each step here, as on a host with a high load.
    Another warning about the integration still counts."""

    async def hagent_step() -> None:
        await asyncio.sleep(0)

    loop = asyncio.get_running_loop()
    loop.set_debug(True)
    loop.slow_callback_duration = 0
    await world.push(inputs=[CLIMATE])
    await asyncio.create_task(hagent_step())
    loop.slow_callback_duration = 60
    slow = [r.getMessage() for r in caplog.records if r.name == "asyncio"]
    assert any("hagent" in message for message in slow)
    assert problems(caplog) == []
    logging.getLogger("asyncio").warning("hagent: another warning")
    logging.getLogger("custom_components.hagent").warning("took 1 second")
    assert problems(caplog) == ["hagent: another warning", "took 1 second"]


@pytest.mark.parametrize("good", [CLIMATE, FAN], ids=["climate", "fan"])
async def test_a_bad_field_of_the_value_stops_no_entity(
    world: World, caplog: pytest.LogCaptureFixture, good: Json
) -> None:
    from .world import GARBAGE  # noqa: PLC0415

    bad = [
        good | {"key": f"bad_{name}_{n}", "value": good["value"] | {name: value}}
        for name in good["value"]
        for n, value in enumerate(GARBAGE)
    ]
    await world.push(inputs=[*bad, good])
    for each in bad:
        world.state("input", good["platform"], each["key"])
    assert problems(caplog) == []


async def test_a_climate_entity_shows_the_value(world: World) -> None:
    await world.push(inputs=[CLIMATE])
    state = world.state("input", "climate", "hall")
    assert state.state == "heat"
    shown = {
        "hvac_modes": ["off", "heat", "heat_cool"],
        "min_temp": 10,
        "max_temp": 30,
        "target_temp_step": 0.5,
        "min_humidity": 20,
        "max_humidity": 70,
        "target_humidity_step": 5,
        "temperature": 20.5,
        "target_temp_low": 18,
        "target_temp_high": 24,
        "humidity": 50,
        "current_temperature": 19.2,
        "current_humidity": 48,
        "hvac_action": "heating",
        "preset_mode": "eco",
        "preset_modes": ["eco", "home"],
        "fan_mode": "auto",
        "fan_modes": ["auto", "low"],
        "swing_mode": "off",
        "swing_modes": ["on", "off"],
        "swing_horizontal_mode": "left",
        "swing_horizontal_modes": ["left", "right"],
    }
    assert {name: state.attributes[name] for name in shown} == shown


async def test_a_climate_entity_without_options_has_no_controls(world: World) -> None:
    plain = item("hall", "climate", hvac_modes=["heat"], target="none", value=None)
    await world.push(inputs=[plain])
    state = world.state("input", "climate", "hall")
    assert state.state == STATE_UNKNOWN
    assert state.attributes["supported_features"] == 0
    assert (state.attributes["min_temp"], state.attributes["max_temp"]) == (7, 35)
    # HA has no way back from "off" without another mode.
    await world.push(inputs=[plain | {"hvac_modes": ["off"]}])
    state = world.state("input", "climate", "hall")
    assert state.attributes["supported_features"] == 0


@pytest.mark.parametrize(
    ("service", "data", "patch"),
    [
        ("set_hvac_mode", {"hvac_mode": "heat_cool"}, {"hvac_mode": "heat_cool"}),
        ("set_temperature", {"temperature": 21.5}, {"target_temperature": 21.5}),
        (
            "set_temperature",
            {"target_temp_low": 17, "target_temp_high": 22, "hvac_mode": "heat_cool"},
            {
                "target_temperature_low": 17.0,
                "target_temperature_high": 22.0,
                "hvac_mode": "heat_cool",
            },
        ),
        ("set_humidity", {"humidity": 55}, {"target_humidity": 55}),
        ("set_preset_mode", {"preset_mode": "home"}, {"preset_mode": "home"}),
        ("set_fan_mode", {"fan_mode": "low"}, {"fan_mode": "low"}),
        ("set_swing_mode", {"swing_mode": "on"}, {"swing_mode": "on"}),
        (
            "set_swing_horizontal_mode",
            {"swing_horizontal_mode": "right"},
            {"swing_horizontal_mode": "right"},
        ),
        ("turn_on", {}, {"on": True}),
        ("turn_off", {}, {"hvac_mode": "off"}),
        ("toggle", {}, {"hvac_mode": "off"}),
    ],
)
async def test_each_climate_action_sends_one_patch(
    world: World, service: str, data: Json, patch: Json
) -> None:
    await world.push(inputs=[CLIMATE])
    assert await world.sent("climate", service, "hall", data) == patch


async def test_the_toggle_of_a_climate_entity_that_is_off(world: World) -> None:
    off = CLIMATE | {"value": CLIMATE["value"] | {"hvac_mode": "off"}}
    await world.push(inputs=[off])
    assert await world.sent("climate", "toggle", "hall") == {"on": True}


async def test_a_climate_action_with_an_unknown_mode_sends_nothing(
    world: World,
) -> None:
    await world.push(inputs=[CLIMATE])
    for service, data in (
        ("set_temperature", {"temperature": 20, "hvac_mode": "cool"}),
        ("set_temperature", {"temperature": 31}),
        ("set_hvac_mode", {"hvac_mode": "cool"}),
    ):
        with pytest.raises(HomeAssistantError):
            await world.call("climate", service, "hall", data)
    assert world.commands == []


async def test_a_fahrenheit_climate_in_a_celsius_ha(world: World) -> None:
    value = {
        "hvac_mode": "heat",
        "target_temperature": 68,
        "current_temperature": 50,
    }
    hall = CLIMATE | {"unit": "°F", "min_temp": 50, "max_temp": 86, "value": value}
    await world.push(inputs=[hall])
    attributes = world.state("input", "climate", "hall").attributes
    assert attributes["temperature"] == 20
    assert attributes["current_temperature"] == 10
    assert (attributes["min_temp"], attributes["max_temp"]) == (10, 30)
    patch = await world.sent("climate", "set_temperature", "hall", {"temperature": 21})
    assert patch == {"target_temperature": 69.8}
    patch = await world.call(
        "climate", "set_temperature", "hall", {"temperature": 21.7}
    )
    assert patch[0]["value"] == {"target_temperature": 71.06}


async def test_a_celsius_climate_in_a_fahrenheit_ha(world: World) -> None:
    world.hass.config.units = US_CUSTOMARY_SYSTEM
    await world.push(inputs=[CLIMATE])
    attributes = world.state("input", "climate", "hall").attributes
    assert attributes["temperature"] == 68.9
    patch = await world.sent("climate", "set_temperature", "hall", {"temperature": 70})
    assert patch == {"target_temperature": 21.11}


async def test_a_rounded_temperature_stays_in_the_limits(world: World) -> None:
    await world.push(inputs=[CLIMATE | {"max_temp": 29.996}])
    patch = await world.sent(
        "climate", "set_temperature", "hall", {"temperature": 29.996}
    )
    assert patch == {"target_temperature": 29.996}


async def test_a_fan_shows_the_value(world: World) -> None:
    await world.push(inputs=[FAN])
    state = world.state("input", "fan", "loft")
    assert state.state == "on"
    assert state.attributes["percentage"] == 50
    assert state.attributes["percentage_step"] == 25
    assert state.attributes["preset_modes"] == ["auto", "sleep"]
    assert state.attributes["oscillating"] is False
    assert state.attributes["direction"] == "forward"
    # A fan with no speed: the state is not the speed.
    await world.push(inputs=[item("loft", "fan", value={"on": True})])
    state = world.state("input", "fan", "loft")
    assert state.state == "on"
    assert "percentage" not in state.attributes
    # Only turn on and turn off.
    assert state.attributes["supported_features"] == 48


@pytest.mark.parametrize(
    ("service", "data", "patch"),
    [
        ("turn_on", {}, {"on": True}),
        ("turn_on", {"percentage": 75}, {"on": True, "percentage": 75}),
        ("turn_on", {"percentage": 0}, {"on": False}),
        ("turn_on", {"preset_mode": "auto"}, {"on": True, "preset_mode": "auto"}),
        ("turn_off", {}, {"on": False}),
        ("toggle", {}, {"on": False}),
        ("set_percentage", {"percentage": 25}, {"percentage": 25}),
        ("set_percentage", {"percentage": 0}, {"on": False}),
        ("increase_speed", {}, {"percentage": 75}),
        ("decrease_speed", {"percentage_step": 50}, {"on": False}),
        ("set_preset_mode", {"preset_mode": "sleep"}, {"preset_mode": "sleep"}),
        ("oscillate", {"oscillating": True}, {"oscillating": True}),
        ("set_direction", {"direction": "reverse"}, {"direction": "reverse"}),
    ],
)
async def test_each_fan_action_sends_one_patch(
    world: World, service: str, data: Json, patch: Json
) -> None:
    await world.push(inputs=[FAN])
    assert await world.sent("fan", service, "loft", data) == patch


async def test_a_fan_action_that_the_fan_does_not_support(world: World) -> None:
    await world.push(inputs=[FAN, item("small", "fan", value={"on": False})])
    with pytest.raises(HomeAssistantError, match="direction"):
        await world.call("fan", "set_direction", "loft", {"direction": "up"})
    with pytest.raises(HomeAssistantError):
        await world.call("fan", "turn_on", "loft", {"preset_mode": "storm"})
    assert world.commands == []
    # HA gives the speed also to a fan with no speed.
    patch = await world.sent("fan", "turn_on", "small", {"percentage": 30})
    assert patch == {"on": True}


async def test_a_read_only_fan(world: World) -> None:
    """An input and an output can have the same key and the same platform."""
    off = FAN | {"value": FAN["value"] | {"on": False, "percentage": 0}}
    await world.push(inputs=[off], outputs=[SHOWN])
    assert world.state("input", "fan", "loft").state == "off"
    state = world.state("output", "fan", "loft")
    assert state.state == "on"
    assert state.attributes["supported_features"] == 0
    # The value wins over an attribute of the agent with the same name.
    assert state.attributes["percentage"] == 50
    assert state.attributes["direction"] == "forward"
    assert state.attributes["a"] == 1
    for service in ("turn_on", "turn_off", "toggle"):
        with pytest.raises(HomeAssistantError):
            await world.hass.services.async_call(
                "fan", service, {"entity_id": state.entity_id}, blocking=True
            )
    assert world.commands == []
    # Each one goes alone.
    await world.push(outputs=[SHOWN])
    assert world.entity_id("input", "fan", "loft") is None
    assert world.state("output", "fan", "loft").state == "on"
    await world.push(inputs=[FAN])
    assert world.entity_id("output", "fan", "loft") is None
    assert world.state("input", "fan", "loft").state == "on"


@pytest.mark.parametrize(
    "name", [p for p in PLATFORMS if p not in {"ai_task", "conversation"}]
)
def test_a_platform_uses_nothing_deprecated(
    name: str, caplog: pytest.LogCaptureFixture
) -> None:
    """HA reports a deprecated member when Python makes the class, so the test
    makes each class again."""
    path = f"custom_components.hagent.{name}"
    module: Any = importlib.import_module(path)
    spec = importlib.util.find_spec(path)
    assert spec is not None
    assert spec.loader is not None
    copy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(copy)
    assert copy is not module
    assert [
        record
        for record in caplog.records
        if record.levelno >= logging.WARNING and not timing_warning(record)
    ] == []
