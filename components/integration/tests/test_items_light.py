"""The light inputs (TASK-275).

These tests also run on HA Core 2026.11 (``tests/world.py``)."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.const import STATE_UNKNOWN
from homeassistant.exceptions import HomeAssistantError

from .world import GARBAGE, Json, World, item, problems

EMPTY = dict.fromkeys(
    (
        "on",
        "brightness",
        "color_mode",
        "color_temp_kelvin",
        "hs_color",
        "xy_color",
        "rgb_color",
        "rgbw_color",
        "rgbww_color",
        "effect",
    )
)
LAMP = item(
    "lamp",
    "light",
    color_modes=["color_temp", "hs", "white"],
    min_color_temp_kelvin=2200,
    max_color_temp_kelvin=6000,
    effects=["off", "candle"],
    transition=True,
    flash=True,
    value=EMPTY
    | {"on": True, "brightness": 128, "color_mode": "hs", "hs_color": [30, 80]},
)


def lamp(*modes: str, **value: Any) -> Json:
    """A light with these color modes and this value."""
    return LAMP | {"color_modes": list(modes), "value": EMPTY | value}


async def again(world: World, data: Json) -> Any:
    """The value of one more ``light.turn_on``."""
    [command] = await world.call("light", "turn_on", "lamp", data)
    return command["value"]


@pytest.mark.parametrize(
    "mode",
    ["color_temp", "rgb", None],
)
async def test_a_bad_field_of_a_light_stops_no_entity(
    world: World, caplog: pytest.LogCaptureFixture, mode: str | None
) -> None:
    good = lamp("color_temp", "hs", "xy", "rgb", "rgbw", "rgbww", "white", on=True)
    values = [*GARBAGE, [0, 0], [1, 1, 1], [0] * 4, [0] * 5, [2.5] * 3, [-1, 500]]
    bad = [
        good
        | {
            "key": f"bad_{name}_{n}",
            "value": EMPTY | {"on": True, "color_mode": mode, name: value},
        }
        for name in EMPTY
        for n, value in enumerate(values)
    ]
    await world.push(inputs=[*bad, good])
    for each in bad:
        world.state("input", "light", each["key"])
    assert problems(caplog) == []


async def test_a_light_shows_the_value(world: World) -> None:
    await world.push(inputs=[LAMP])
    state = world.state("input", "light", "lamp")
    assert state.state == "on"
    shown = {
        "supported_color_modes": ["color_temp", "hs", "white"],
        "min_color_temp_kelvin": 2200,
        "max_color_temp_kelvin": 6000,
        "effect_list": ["off", "candle"],
        "effect": "off",
        "brightness": 128,
        "color_mode": "hs",
        "hs_color": (30, 80),
        "rgb_color": (255, 153, 51),
        # effect 4, flash 8 and transition 32.
        "supported_features": 44,
    }
    assert {name: state.attributes[name] for name in shown} == shown
    # Off: HA hides the last brightness and colour.
    await world.push(inputs=[LAMP | {"value": LAMP["value"] | {"on": False}}])
    state = world.state("input", "light", "lamp")
    assert (state.state, state.attributes["brightness"]) == ("off", None)
    # Nobody set it.
    await world.push(inputs=[LAMP | {"value": EMPTY}])
    assert world.state("input", "light", "lamp").state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("mode", "field", "value", "shown"),
    [
        ("color_temp", "color_temp_kelvin", 2700, 2700),
        ("xy", "xy_color", [0.5, 0.4], (0.5, 0.4)),
        ("rgb", "rgb_color", [255, 0, 9], (255, 0, 9)),
        ("rgbw", "rgbw_color", [255, 0, 9, 1], (255, 0, 9, 1)),
        ("rgbww", "rgbww_color", [255, 0, 9, 1, 2], (255, 0, 9, 1, 2)),
        ("white", "brightness", 77, 77),
    ],
)
async def test_each_color_mode_shows(
    world: World, mode: str, field: str, value: Any, shown: Any
) -> None:
    modes = ("hs", "white") if mode == "white" else (mode,)
    await world.push(inputs=[lamp(*modes, on=True, color_mode=mode, **{field: value})])
    state = world.state("input", "light", "lamp")
    assert (state.attributes["color_mode"], state.attributes[field]) == (mode, shown)


OFF = {"on": False}
ON = {"on": True}


@pytest.mark.parametrize(
    ("service", "data", "patch"),
    [
        ("turn_on", {}, ON),
        ("turn_on", {"brightness": 9}, ON | {"brightness": 9}),
        ("turn_on", {"brightness_pct": 50}, ON | {"brightness": 128}),
        ("turn_on", {"brightness_step": 10}, ON | {"brightness": 138}),
        ("turn_on", {"brightness": 0, "transition": 2}, OFF | {"transition": 2}),
        ("turn_on", {"brightness_step": -200}, OFF),
        ("turn_on", {"hs_color": [10, 20]}, ON | {"hs_color": [10, 20]}),
        ("turn_on", {"color_name": "red"}, ON | {"hs_color": [0, 100]}),
        ("turn_on", {"rgb_color": [0, 0, 255]}, ON | {"hs_color": [240, 100]}),
        ("turn_on", {"color_temp_kelvin": 2700}, ON | {"color_temp_kelvin": 2700}),
        # HA does not check the range.
        ("turn_on", {"color_temp_kelvin": 9000}, ON | {"color_temp_kelvin": 6000}),
        ("turn_on", {"color_temp_kelvin": 1}, ON | {"color_temp_kelvin": 2200}),
        ("turn_on", {"white": 50}, ON | {"color_mode": "white", "brightness": 50}),
        ("turn_on", {"white": True}, ON | {"color_mode": "white", "brightness": 128}),
        ("turn_on", {"white": 0}, OFF),
        ("turn_on", {"effect": "candle"}, ON | {"effect": "candle"}),
        ("turn_on", {"transition": 600}, ON | {"transition": 600}),
        ("turn_on", {"transition": 9999}, ON | {"transition": 6553}),
        ("turn_on", {"transition": 0}, ON | {"transition": 0}),
        ("turn_on", {"flash": "short"}, ON | {"flash": "short"}),
        ("turn_off", {}, OFF),
        ("turn_off", {"transition": 3, "flash": "long"}, None),
        ("toggle", {}, OFF),
        ("toggle", {"transition": 1.5}, OFF | {"transition": 1.5}),
    ],
)
async def test_each_action_sends_one_patch(
    world: World, service: str, data: Json, patch: Json | None
) -> None:
    await world.push(inputs=[LAMP])
    want = OFF | data if patch is None else patch
    assert await world.sent("light", service, "lamp", data) == want


async def test_a_temperature_out_of_the_range_on_a_light_with_two_whites(
    world: World,
) -> None:
    """HA 2026.10 gives a negative part for it, and the app would refuse the action."""
    warm = lamp("rgbww", on=True, brightness=100) | {
        "min_color_temp_kelvin": 2700,
        "max_color_temp_kelvin": 5000,
    }
    await world.push(inputs=[warm])
    for kelvin, want in (
        (2000, [0, 0, 0, 0, 100]),
        (9000, [0, 0, 0, 100, 0]),
        (2700, [0, 0, 0, 0, 100]),
    ):
        data = {"color_temp_kelvin": kelvin, "brightness": 100}
        sent = await again(world, data)
        assert sent == ON | {"brightness": 100, "rgbww_color": want}
    # Two strong whites stay as they are.
    sent = await again(world, {"rgbww_color": [9, 0, 0, 255, 200]})
    assert sent == ON | {"rgbww_color": [9, 0, 0, 255, 200]}


async def test_a_refused_change_shows_the_error(world: World) -> None:
    await world.push(inputs=[LAMP])
    world.error = ("invalid_value", "effect must be one of: off, candle")
    with pytest.raises(HomeAssistantError, match="effect must be one of"):
        await world.call("light", "turn_on", "lamp", {"effect": "storm"})
    assert world.state("input", "light", "lamp").attributes["effect"] == "off"
