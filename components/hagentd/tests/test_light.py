"""TASK-275: the light input.

As in ``test_machine_inputs.py``, each test plays a machine agent over its socket,
with the real router, harness and inbox.
"""

from __future__ import annotations

import json
from functools import partial
from typing import Any

import pytest
from hagent_app.inputs import changes
from hagent_app.inputs.spec import InputValueError, parse_spec
from hagent_app.link.protocol import for_revision
from hagent_app.tools.stores import StoreError
from pydantic import ValidationError
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_machine_inputs import _change, _put, _refused, _waiting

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
FAN = {"name": "Fan", "platform": "fan"}
# No colour, so nothing else in the room hides an error.
PLAIN = {"name": "Lamp", "platform": "light"}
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


async def test_there_is_no_light_output(env: Env) -> None:
    agent = await env.machine_agent()
    body = {"name": "Lamp", "platform": "light"}
    assert (await env.call(agent.id, "PUT", "/outputs/lamp", body))[0] == 400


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


async def test_a_new_spec_keeps_the_fields_that_fit(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "lamp", LAMP)
    await _set(env, agent.id, {"brightness": 9, "color_temp_kelvin": 6000})
    await _set(env, agent.id, {"effect": "candle"})
    narrow = {**LAMP, "max_color_temp_kelvin": 5000, "effects": ["off"]}
    value = (await _put(env, agent.id, "lamp", narrow))["value"]
    # The colour temperature moves to the nearest limit.
    white = {"on": True, "brightness": 9, "color_mode": "color_temp"}
    assert value == EMPTY | white | {"color_temp_kelvin": 5000}
    cold = {**narrow, "min_color_temp_kelvin": 5500, "max_color_temp_kelvin": 6500}
    value = (await _put(env, agent.id, "lamp", cold))["value"]
    assert value == EMPTY | white | {"color_temp_kelvin": 5500}
    dim = {"name": "Lamp", "platform": "light", "color_modes": ["brightness"]}
    assert (await _put(env, agent.id, "lamp", dim))["value"] == {
        "on": True,
        "brightness": 9,
    }


def test_the_room_of_a_light_is_its_worst_case() -> None:
    wild = "\U0001f600" * 24
    spec = parse_spec({**LAMP, "key": "x", "effects": ["a", wild]})
    for color in (
        {"hs_color": [359.999, 99.999]},
        {"xy_color": [0.123456, 0.123456]},
        {"rgbww_color": [255] * 5},
        {"color_temp_kelvin": 6500},
    ):
        patch = {"on": False, "brightness": 255, "effect": wild, **color}
        value = changes.apply(spec, None, {}, patch, "agent").value
        assert len(json.dumps(value)) <= changes.value_room(spec)


@pytest.mark.parametrize(
    ("spec", "patch"),
    [
        # Fewer characters, but more bytes: JSON writes each one with 6.
        ({**PLAIN, "effects": ["a" * 64, "\u5b57" * 49]}, {"effect": "\u5b57" * 49}),
        # ``null`` is longer than the value.
        ({**PLAIN, "color_modes": ["brightness"]}, {"on": False}),
        ({**PLAIN, "effects": ["a"]}, {"on": False}),
        (
            {**FAN, "preset_modes": ["a" * 64, "\u5b57" * 49]},
            {"preset_mode": "\u5b57" * 49},
        ),
        ({**FAN, "preset_modes": ["a"]}, {"on": False}),
    ],
)
def test_the_room_counts_the_bytes_of_json(
    spec: dict[str, Any], patch: dict[str, Any]
) -> None:
    parsed = parse_spec({**spec, "key": "x"})
    value = changes.apply(parsed, None, {}, patch, "agent").value
    assert len(json.dumps(value)) <= changes.value_room(parsed)


# --------------------------------------------- transition, flash and merge


async def _item(env: Env, agent_id: str, count: int) -> dict[str, Any]:
    """The data of the one item that holds ``count`` changes."""
    [item] = await _waiting(env, agent_id, count)
    return dict(item["data"]["data"])


async def test_an_action_reaches_the_agent_and_no_value(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "lamp", LAMP)
    await _change(
        env, agent.id, "lamp", {"on": True, "brightness": 9, "transition": 2.5}
    )
    data = await _item(env, agent.id, 1)
    assert data["changes"] == {"on": True, "brightness": 9}
    assert data["action"] == {"transition": 2.5}
    want = EMPTY | {"on": True, "brightness": 9}
    assert data["value"] == want
    [sent] = await env.inputs.link_inputs(agent.id)
    # In the spec, both are options.
    assert (sent["value"], sent["transition"], sent["flash"]) == (want, True, True)
    # A transition with no change is nothing to do.
    again = {"on": True, "transition": 9}
    assert await _change(env, agent.id, "lamp", again) == {"status": "unchanged"}
    # The agent reports a state, not how it got there.
    for body in ({"on": False, "transition": 2}, {"on": True, "flash": "short"}):
        assert (await _set(env, agent.id, body))[0] == 400


async def test_a_flash_alone_reaches_the_agent(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "lamp", LAMP)
    await _set(env, agent.id, {"on": True, "brightness": 9})
    read = "SELECT * FROM managed_inputs WHERE agent_id = ?"
    [before] = await env.db(read, agent.id)
    done = await _change(env, agent.id, "lamp", {"on": True, "flash": "short"})
    assert done["status"] == "queued"
    data = await _item(env, agent.id, 1)
    assert (data["changes"], data["action"]) == ({}, {"flash": "short"})
    assert data["value"]["brightness"] == 9
    [after] = await env.db(read, agent.id)
    assert tuple(after) == tuple(before)

    async def broken(_request: Any) -> Any:
        raise StoreError("queue_full", "no")

    env.inputs.submit = broken
    assert (
        await _refused(env, agent.id, "lamp", {"on": True, "flash": "long"})
        == "queue_full"
    )
    [after] = await env.db(read, agent.id)
    assert tuple(after) == tuple(before)


@pytest.mark.parametrize(
    "bad",
    [
        *({"transition": v} for v in (-1, 6554, "2", None, NAN, INF, True, [1])),
        *({"flash": v} for v in ("medium", True, None, ["short"], "\ud800")),
    ],
)
async def test_a_bad_action_is_refused(env: Env, bad: dict[str, Any]) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "lamp", LAMP)
    patch = {"on": True, **bad}
    assert await _refused(env, agent.id, "lamp", patch) == "invalid_value"


async def test_an_action_needs_its_option(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "lamp", {"name": "Lamp", "platform": "light"})
    for more in ({"transition": 1}, {"flash": "short"}):
        patch = {"on": True, **more}
        assert await _refused(env, agent.id, "lamp", patch) == "invalid_value"


@pytest.mark.parametrize(
    ("patches", "changed", "action"),
    [
        # The fields merge.
        (
            [{"on": True, "brightness": 9}, {"on": True, "hs_color": [30, 80]}],
            {"on": True, "brightness": 9, "color_mode": "hs", "hs_color": [30, 80]},
            None,
        ),
        # The colour that is gone shows as ``null``.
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
        # A sunrise that waits does not slow down a plain "off".
        ([{"on": True, "transition": 600}, {"on": False}], {"on": False}, None),
        # A flash changes no value, so the transition stays.
        (
            [{"on": True, "transition": 6}, {"on": True, "flash": "long"}],
            {"on": True},
            {"transition": 6, "flash": "long"},
        ),
        # The transition of a flash is not the one of the change that waits.
        (
            [
                {"on": True, "transition": 600},
                {"on": True, "flash": "short", "transition": 1},
            ],
            {"on": True},
            {"transition": 600, "flash": "short"},
        ),
        (
            [{"on": True}, {"on": True, "flash": "short", "transition": 1}],
            {"on": True},
            {"flash": "short"},
        ),
        (
            [{"on": True, "flash": "long"}, {"on": True, "brightness": 9}],
            {"on": True, "brightness": 9},
            {"flash": "long"},
        ),
        (
            [{"on": True, "flash": "long"}, {"on": True, "flash": "short"}],
            {"on": True},
            {"flash": "short"},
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


def test_an_integration_of_revision_21_keeps_the_other_new_kinds() -> None:
    inputs = [{"key": k, "platform": k} for k in ("button", "climate", "fan", "light")]
    outputs = [{"key": "event", "platform": "event"}]
    agent = {"id": "1", "outputs": outputs, "inputs": inputs}
    message: dict[str, Any] = {"type": "agent", "agent": agent}
    for revision, count, events in ((0, 1, []), (20, 1, []), (21, 3, outputs)):
        got = for_revision(message, revision)["agent"]
        assert (got["inputs"], got["outputs"]) == (inputs[:count], events)
    assert for_revision(message, 22) is message


def _none() -> None:
    """No integration."""


async def test_a_put_names_the_revision_that_a_light_needs(env: Env) -> None:
    agent = await env.machine_agent()
    for revision, needed in ((20, 22), (21, 22), (22, None), (None, None)):
        env.inputs.integration_revision = partial(int, revision) if revision else _none
        warning = (await _put(env, agent.id, "lamp", LAMP)).get("warning")
        if needed is None:
            assert warning is None
        else:
            assert warning["code"] == "integration_too_old"
            assert f"revision {needed};" in warning["message"]
    env.inputs.integration_revision = lambda: 20
    warning = (await _put(env, agent.id, "f", {"name": "F", "platform": "fan"}))[
        "warning"
    ]
    assert "revision 21;" in warning["message"]


async def test_the_user_can_refuse_lights(env: Env) -> None:
    agent = await env.machine_agent(guardrails={"output_platforms": ["fan"]})
    assert (await env.call(agent.id, "PUT", "/inputs/lamp", LAMP))[0] == 400
    agent = await env.machine_agent(
        name="Other", guardrails={"output_platforms": ["light"]}
    )
    await _put(env, agent.id, "lamp", LAMP)
