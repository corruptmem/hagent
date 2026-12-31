"""TASK-275: the light input.

As in ``test_machine_inputs.py``, each test plays a machine agent over its socket,
with the real router, harness and inbox.
"""

from __future__ import annotations

from typing import Any

import pytest
from hagent_app.inputs import changes
from hagent_app.inputs.spec import InputValueError, parse_spec
from pydantic import ValidationError
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_machine_inputs import _change, _put, _waiting

LAMP: dict[str, Any] = {
    "name": "Lamp",
    "platform": "light",
    "color_modes": ["color_temp", "hs", "xy", "rgb", "rgbw", "rgbww", "white"],
    "min_color_temp_kelvin": 2200,
    "max_color_temp_kelvin": 6500,
    "effects": ["off", "candle"],
    "transition": True,
    "flash": True,
}
COLORS = (
    "color_temp_kelvin",
    "hs_color",
    "xy_color",
    "rgb_color",
    "rgbw_color",
    "rgbww_color",
)
EMPTY = dict.fromkeys(("on", "brightness", "color_mode", *COLORS, "effect"))


def _light(
    *patches: Any, writer: changes.Writer = "agent", **spec: Any
) -> dict[str, Any]:
    """The value after each patch."""
    parsed = parse_spec({**LAMP, "key": "x", **spec})
    value: Any = None
    for patch in patches:
        value = changes.apply(parsed, value, {}, patch, writer).value
    return dict(value)


async def _set(env: Env, agent_id: str, value: Any) -> tuple[int, Any]:
    return await env.call(agent_id, "POST", "/inputs/lamp/value", {"value": value})


# ------------------------------------------------------------- the spec


@pytest.mark.parametrize(
    "bad",
    [
        {"color_modes": []},
        {"color_modes": ["hs", "hs"]},
        {"color_modes": ["unknown"]},
        {"color_modes": ["onoff", "brightness"]},
        {"color_modes": ["brightness", "hs"]},
        {"color_modes": ["white"]},
        {"color_modes": ["white", "color_temp"]},
        {"color_modes": "hs"},
        {"color_modes": [["hs"]]},
        {"min_color_temp_kelvin": 3000},
        {"color_modes": ["hs"], "max_color_temp_kelvin": 3000},
        {"color_modes": ["color_temp"], "min_color_temp_kelvin": 999},
        {"color_modes": ["color_temp"], "max_color_temp_kelvin": 40_001},
        {"color_modes": ["color_temp"], "min_color_temp_kelvin": 6535},
        {"color_modes": ["color_temp"], "min_color_temp_kelvin": None},
        {"effects": []},
        {"effects": ["a", "a"]},
        {"transition": 1},
        {"flash": "short"},
        {"initial": True},
        {"colour": "red"},
    ],
)
def test_a_bad_spec_fails(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        parse_spec({"key": "x", "name": "Lamp", "platform": "light", **bad})


@pytest.mark.parametrize(
    ("modes", "names"),
    [
        (None, ["on"]),
        (["brightness"], ["on", "brightness"]),
        (["hs"], ["on", "brightness", "color_mode", "hs_color"]),
        (["rgbww"], ["on", "brightness", "color_mode", "rgbww_color"]),
    ],
)
async def test_a_light_has_only_the_fields_of_its_modes(
    env: Env, modes: list[str] | None, names: list[str]
) -> None:
    agent = await env.machine_agent()
    spec = {"name": "Lamp", "platform": "light"} | (
        {} if modes is None else {"color_modes": modes}
    )
    made = await _put(env, agent.id, "lamp", spec)
    assert made["color_modes"] == (modes or ["onoff"])
    assert made["value"] == dict.fromkeys(names)
    # HA converts a colour for rgbww with this range.
    assert made.get("min_color_temp_kelvin") == (2000 if modes == ["rgbww"] else None)
    assert (await _set(env, agent.id, {"on": True, "effect": "candle"}))[0] == 400
    for name in {"brightness", *COLORS} - set(names):
        assert (await _set(env, agent.id, {name: 1}))[0] == 400
    # The same body changes nothing, also with a range that the app added.
    again = await _put(env, agent.id, "lamp", spec)
    assert again["updated_at"] == made["updated_at"]


# ------------------------------------------------------------ the value


@pytest.mark.parametrize(
    ("patches", "want"),
    [
        ([{"on": True}], {"on": True}),
        ([{"brightness": 9}], {"on": True, "brightness": 9}),
        # Off keeps each field, and on alone brings it back.
        (
            [
                {"brightness": 9, "hs_color": [30, 80], "effect": "candle"},
                {"on": False},
            ],
            {"brightness": 9, "color_mode": "hs", "hs_color": [30, 80]}
            | {"on": False, "effect": "candle"},
        ),
        (
            [{"brightness": 9, "rgb_color": [1, 2, 3]}, {"on": False}, {"on": True}],
            {"on": True, "brightness": 9, "color_mode": "rgb", "rgb_color": [1, 2, 3]},
        ),
        ([{"brightness": 9}, {"brightness": 0}], {"on": False, "brightness": 9}),
        ([{"on": False, "brightness": 0}], {"on": False}),
        # A write can set the fields for the next time.
        ([{"on": False, "brightness": 7}], {"on": False, "brightness": 7}),
        # One colour takes the place of the other one, and the effect stays.
        (
            [{"effect": "candle"}, {"xy_color": [0.1, 1]}, {"color_temp_kelvin": 2700}],
            {"on": True, "effect": "candle", "color_mode": "color_temp"}
            | {"color_temp_kelvin": 2700},
        ),
        ([{"effect": "candle"}, {"effect": None}], {"on": True}),
        (
            [{"hs_color": [30, 80]}, {"color_mode": "white", "brightness": 5}],
            {"on": True, "color_mode": "white", "brightness": 5},
        ),
        (
            [{"hs_color": [30, 80]}, {"color_mode": "hs", "brightness": 5}],
            {"on": True, "color_mode": "hs", "hs_color": [30, 80], "brightness": 5},
        ),
        (
            [{"hs_color": [30, 80]}, {"color_mode": "rgbw"}],
            {"on": True, "color_mode": "rgbw"},
        ),
        ([{"hs_color": [30, 80]}, {"color_mode": None}], {"on": True}),
        (
            [{"hs_color": [30, 80]}, {"hs_color": None}],
            {"on": True, "color_mode": "hs"},
        ),
        # The decimals of HA.
        (
            [{"hs_color": [30.00049, 79.99951]}],
            {"on": True, "color_mode": "hs", "hs_color": [30, 80]},
        ),
        (
            [{"xy_color": [0.12345678, 0]}],
            {"on": True, "color_mode": "xy", "xy_color": [0.123457, 0]},
        ),
        (
            [{"rgbww_color": [0, 1, 2, 3, 255.0]}],
            {"on": True, "color_mode": "rgbww", "rgbww_color": [0, 1, 2, 3, 255]},
        ),
    ],
)
def test_the_rules_of_a_light(patches: list[Any], want: dict[str, Any]) -> None:
    for writer in ("agent", "ha"):
        assert _light(*patches, writer=writer) == EMPTY | want


NAN, INF = float("nan"), float("inf")


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {},
        {"on": None},
        {"on": 1},
        {"colour": "red"},
        {"white": 5},
        {"on": True, "brightness": 0},
        *({"brightness": v} for v in (-1, 256, 1.5, "5", True, NAN, INF, 10**400)),
        *({"color_temp_kelvin": v} for v in (2199, 6501, 0, "warm", NAN, [2700])),
        *({"hs_color": v} for v in ([361, 0], [0, 101], [-1, 0], [1], [1, 2, 3])),
        *({"hs_color": v} for v in ([NAN, 1], [INF, 1], "ab", {"h": 1}, [None, 1])),
        *({"xy_color": v} for v in ([1.1, 0], [0, -0.1], [True, 0], [])),
        *({"rgb_color": v} for v in ([1, 2], [1, 2, 3, 4], [1, 2, 256], [1, 2, 0.5])),
        {"rgbw_color": [1, 2, 3]},
        {"rgbww_color": [1, 2, 3, 4]},
        {"rgbww_color": [0] * 10_000},
        {"hs_color": [1, 2], "rgb_color": [1, 2, 3]},
        {"hs_color": [1, 2], "color_mode": "rgb"},
        {"hs_color": [1, 2], "color_mode": None},
        {"color_mode": "onoff"},
        {"color_mode": "unknown"},
        {"color_mode": ["hs"]},
        {"effect": "storm"},
        {"effect": "\ud800"},
        {"effect": ["candle"]},
    ],
)
def test_a_bad_patch_is_refused(bad: Any) -> None:
    spec = parse_spec({**LAMP, "key": "x"})
    for writer in ("agent", "ha"):
        with pytest.raises(InputValueError):
            changes.apply(spec, None, {}, bad, writer)


# --------------------------------------------- transition, flash and merge


async def _item(env: Env, agent_id: str, count: int) -> dict[str, Any]:
    """The data of the one item that holds ``count`` changes."""
    [item] = await _waiting(env, agent_id, count)
    return dict(item["data"]["data"])


@pytest.mark.parametrize(
    ("patches", "changed", "action"),
    [
        (
            [{"on": True, "brightness": 9}, {"on": True, "hs_color": [30, 80]}],
            {"on": True, "brightness": 9, "color_mode": "hs", "hs_color": [30, 80]},
            None,
        ),
        (
            [{"on": True, "hs_color": [3, 8]}, {"on": True, "color_temp_kelvin": 2700}],
            {"on": True, "color_mode": "color_temp", "color_temp_kelvin": 2700}
            | {"hs_color": None},
            None,
        ),
        (
            [{"on": True, "transition": 600}, {"on": False, "transition": 2}],
            {"on": False},
            {"transition": 2},
        ),
        (
            [
                {"on": True, "transition": 600},
                {"on": True, "flash": "short", "transition": 1},
            ],
            {"on": True},
            {"transition": 600, "flash": "short"},
        ),
        (
            [{"on": True, "flash": "long"}, {"on": True, "brightness": 9}],
            {"on": True, "brightness": 9},
            {"flash": "long"},
        ),
    ],
)
async def test_the_changes_that_wait_are_one_item(
    env: Env,
    patches: list[Any],
    changed: dict[str, Any],
    action: dict[str, Any] | None,
) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "lamp", LAMP)
    for patch in patches:
        await _change(env, agent.id, "lamp", patch)
    data = await _item(env, agent.id, len(patches))
    assert (data["changes"], data.get("action")) == (changed, action)


# --------------------------------------------------- an older integration
