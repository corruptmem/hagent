"""TASK-272: the kinds of managed inputs and outputs that TASK-272 adds, and the
rules that they share.

As in ``test_machine_inputs.py``, each test plays a machine agent over its
socket, with the real router, harness and inbox.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, get_args

import pytest
from hagent_app.entities import climate, pattern, times, units
from hagent_app.inputs import changes
from hagent_app.inputs import spec as input_spec
from hagent_app.inputs.spec import (
    ClimateSpec,
    InputValueError,
    check_value,
    parse_spec,
)
from hagent_app.link.protocol import (
    for_revision,
    integration_revision,
    old_warning,
    parse_input,
)
from hagent_app.outputs import OutputsComponent
from hagent_app.outputs import spec as output_spec
from hagent_app.tools.stores import StoreError
from pydantic import ValidationError
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_machine_inputs import _change, _put, _refused, _waiting

DATE = {"name": "Day", "platform": "date"}
TIME = {"name": "Wake", "platform": "time"}
MOMENT = {"name": "Next", "platform": "datetime"}


# ------------------------------------------------------- dates and times


@pytest.mark.parametrize(
    ("spec", "value", "stored", "bad"),
    [
        (
            DATE,
            "2026-02-28",
            "2026-02-28",
            [None, 20260228, "2026-02-30", "20260228", "2026-W09-6", "٢٠٢٦-02-28"],
        ),
        (
            TIME,
            "07:30:00",
            "07:30:00",
            [None, "07:30", "24:00:00", "7:30:00", "07:30:00.5", "07:30:00Z"],
        ),
        (
            MOMENT,
            "2026-01-31T08:30:00.75+01:00",
            "2026-01-31T07:30:00+00:00",
            [
                None,
                "2026-01-31T08:30:00",
                "2026-01-31 08:30:00Z",
                "2026-01-31T24:00:00Z",
                "0001-01-01T00:00:00+01:00",
                "9999-12-31T23:59:59-01:00",
                "2026-01-31T08:30:00+25:00",
            ],
        ),
    ],
    ids=["date", "time", "datetime"],
)
async def test_a_time_input_keeps_one_form(
    env: Env, spec: dict[str, Any], value: str, stored: str, bad: list[Any]
) -> None:
    parsed = parse_spec({**spec, "key": "x"})
    for wrong in bad:
        with pytest.raises(InputValueError):
            check_value(parsed, wrong)
        if wrong is not None:
            with pytest.raises(ValidationError):
                parse_spec({**spec, "key": "x", "initial": wrong})
    agent = await env.machine_agent()
    made = await _put(env, agent.id, "it", {**spec, "initial": value})
    assert (made["value"], made["value_at"]) == (stored, None)
    # The person gives the same value in another form: nothing changed.
    assert await _change(env, agent.id, "it", value) == {"status": "unchanged"}
    assert await _refused(env, agent.id, "it", bad[1]) == "invalid_value"


def test_an_equal_moment_has_one_form() -> None:
    assert times.parse_moment("2026-01-31T07:30:00Z") == times.parse_moment(
        "2026-01-31T08:30:00+01:00"
    )


# ------------------------------------------------- options of old kinds

SENSOR = {"name": "S", "platform": "sensor"}
NUMBER = {"name": "N", "platform": "number", "min": 0, "max": 9}
TEXT = {"name": "T", "platform": "text"}
COMMON = {
    "entity_category": "diagnostic",
    "enabled_default": False,
    "visible_default": False,
    "attribution": "Data of the test",
}


def _outputs(env: Env) -> OutputsComponent:
    outputs = env.machine.outputs
    assert outputs is not None
    return outputs


async def _output(env: Env, agent_id: str, key: str, **spec: Any) -> dict[str, Any]:
    status, body = await env.call(agent_id, "PUT", f"/outputs/{key}", spec)
    assert status in {200, 201}, body
    return dict(body)


async def _publish(
    env: Env, agent_id: str, key: str, **body: Any
) -> tuple[int, dict[str, Any]]:
    status, _ = await env.call(agent_id, "POST", f"/outputs/{key}/value", body)
    [row] = [o for o in await _outputs(env).link_outputs(agent_id) if o["key"] == key]
    return status, row


async def test_the_common_options_reach_the_link(env: Env) -> None:
    agent = await env.machine_agent()
    plain = await _output(env, agent.id, "plain", **SENSOR)
    assert not set(COMMON) & set(plain)
    row = await _output(env, agent.id, "a", **SENSOR, **COMMON)
    assert {k: row[k] for k in COMMON} == COMMON
    more = {**COMMON, "entity_category": "config", "assumed_state": True}
    made = await _put(env, agent.id, "b", {**TEXT, **more})
    assert {k: made[k] for k in more} == more
    [linked] = await env.inputs.link_inputs(agent.id)
    assert {k: linked[k] for k in more} == more


async def test_a_device_has_more_fields(env: Env) -> None:
    agent = await env.machine_agent()
    fields = {
        "manufacturer": "Maker",
        "model_id": "M-1",
        "sw_version": "1.2",
        "hw_version": "3",
        "serial_number": "42",
        "configuration_url": "http://device.example:8080/x?y=1",
    }
    url = "/outputs/devices/d"
    status, _ = await env.call(agent.id, "PUT", url, {"name": "D", **fields})
    assert status == 201
    [device] = await _outputs(env).link_devices(agent.id)
    assert {k: device[k] for k in fields} == fields
    for bad in (
        "ftp://device.example",
        "javascript:alert(1)",
        "http://",
        "http://user:word@device.example",
        "http://device.example/a b",
        "http://device.example:99999",
        "http://device.example/" + "a" * 500,
    ):
        body = {"name": "D", "configuration_url": bad}
        assert (await env.call(agent.id, "PUT", url, body))[0] == 400, bad


@pytest.mark.parametrize(
    "spec",
    [
        {**SENSOR, "entity_category": "config"},
        {**SENSOR, "enabled_default": "no"},
        {**SENSOR, "suggested_display_precision": 2},
        {**SENSOR, "unit": "W", "suggested_display_precision": 16},
        {**SENSOR, "unit": "W", "suggested_display_precision": True},
        {**SENSOR, "unit": "W", "device_class": "power", "suggested_unit": "kWh"},
        {**SENSOR, "unit": "°", "state_class": "measurement_angle", "options": ["a"]},
        {**SENSOR, "unit": "W", "state_class": "measurement_angle"},
        {**SENSOR, "device_class": "timestamp", "unit": "s"},
        {**SENSOR, "device_class": "uptime", "state_class": "measurement"},
        {"name": "B", "platform": "binary_sensor", "suggested_unit": "W"},
    ],
)
async def test_a_bad_output_option_is_refused(env: Env, spec: dict[str, Any]) -> None:
    agent = await env.machine_agent()
    status, body = await env.call(agent.id, "PUT", "/outputs/x", spec)
    assert (status, body["error"]["code"]) == (400, "bad_request")


async def test_the_sensor_options(env: Env) -> None:
    agent = await env.machine_agent()
    good: list[dict[str, Any]] = [
        {"unit": "W", "device_class": "power", "suggested_unit": "kW"},
        {"unit": "W", "suggested_display_precision": 0},
        {
            "unit": "°",
            "state_class": "measurement_angle",
            "device_class": "wind_direction",
        },
    ]
    for at, more in enumerate(good):
        row = await _output(env, agent.id, f"s{at}", **SENSOR, **more)
        assert {k: row[k] for k in more} == more


async def test_a_time_sensor(env: Env) -> None:
    agent = await env.machine_agent()
    for key, value, stored, wrong in (
        ("date", "2026-02-28", "2026-02-28", "2026-02-30"),
        (
            "timestamp",
            "2026-02-28T01:00:00+01:00",
            "2026-02-28T00:00:00+00:00",
            "2026-02-28T01:00:00",
        ),
        ("uptime", "2026-02-28T00:00:00Z", "2026-02-28T00:00:00+00:00", 3600),
    ):
        await _output(env, agent.id, key, **SENSOR, device_class=key)
        assert (await _publish(env, agent.id, key, value=value))[0] == 200
        status, row = await _publish(env, agent.id, key, value=wrong)
        assert (status, row["value"]) == (400, stored)


async def test_an_old_uptime_sensor_breaks_no_read(env: Env) -> None:
    """Before revision 21 the app took a number and a unit here."""
    agent = await env.machine_agent()
    await _output(env, agent.id, "up", **SENSOR, device_class="uptime")
    await env.db(
        "UPDATE managed_outputs SET value = '3600', value_at = created_at, spec ="
        " json_set(spec, '$.unit', 's', '$.state_class', 'measurement')"
        " WHERE agent_id = ?",
        agent.id,
    )
    [row] = await _outputs(env).link_outputs(agent.id)
    assert (row["unit"], row["value"]) == ("s", None)
    status, row = await _publish(env, agent.id, "up", value="2026-02-28T00:00:00Z")
    assert (status, row["value"]) == (200, "2026-02-28T00:00:00+00:00")


async def test_an_unavailable_output(env: Env) -> None:
    agent = await env.machine_agent()
    await _output(env, agent.id, "a", **SENSOR)
    status, row = await _publish(env, agent.id, "a", value="x")
    assert (status, "available" in row) == (200, False)
    status, row = await _publish(env, agent.id, "a", available=False)
    assert (status, row["value"], row["available"]) == (200, None, False)
    # An unknown value is another state than an unavailable output.
    status, row = await _publish(env, agent.id, "a", value=None)
    assert (status, "available" in row) == (200, False)
    status, row = await _publish(env, agent.id, "a", value="x", available=True)
    assert (status, row["value"], "available" in row) == (200, "x", False)
    for bad in ({"value": "y", "available": False}, {"available": True}, {}):
        assert (await _publish(env, agent.id, "a", **bad))[0] == 400
    assert (await _publish(env, agent.id, "a", value="y", available=1))[0] == 400


async def test_last_reset_is_a_part_of_the_value(env: Env) -> None:
    agent = await env.machine_agent()
    total = {**SENSOR, "unit": "kWh", "state_class": "total"}
    await _output(env, agent.id, "a", **total)
    await _output(env, agent.id, "b", **SENSOR)
    first = "2026-02-01T00:00:00+00:00"
    second = "2026-03-01T00:00:00+00:00"
    for moment in (first, second):
        status, row = await _publish(env, agent.id, "a", value=0, last_reset=moment)
        assert (status, row["last_reset"]) == (200, moment)
    status, row = await _publish(env, agent.id, "a", value=1, last_reset="now")
    assert (status, row["last_reset"]) == (400, second)
    status, _ = await _publish(env, agent.id, "b", value="x", last_reset=first)
    assert status == 400
    # The new spec has no total, so the time goes.
    row = await _output(env, agent.id, "a", **{**total, "state_class": "measurement"})
    assert "last_reset" not in row


async def test_the_number_class_must_permit_the_unit(env: Env) -> None:
    agent = await env.machine_agent()
    good = {"device_class": "temperature", "unit": "°C"}
    made = await _put(env, agent.id, "n", {**NUMBER, **good})
    assert made["device_class"] == "temperature"
    for bad in (
        {"device_class": "temperature"},
        {"device_class": "temperature", "unit": "W"},
        {"device_class": "enum"},
        {"device_class": "date"},
        {"device_class": "none_such"},
    ):
        status, _ = await env.call(agent.id, "PUT", "/inputs/n", {**NUMBER, **bad})
        assert status == 400, bad


def test_a_unit_has_the_spelling_of_home_assistant() -> None:
    assert units.fits("voltage", "\u00b5V")
    assert units.converts("voltage", "\u00b5V", "V")
    assert not units.converts(None, "W", "kW")


# ---------------------------------------------------------- the pattern


@pytest.mark.parametrize(
    "good",
    [r"[A-Z]{2}\d{4}", r"\d+\.\d*", "[^a-z]{1,9}x", "a.c", r"[\w\-]+", "ab?c?"],
)
def test_a_small_pattern(good: str) -> None:
    assert pattern.check_pattern(good) == good


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "(a+)+b",
        "a|b",
        "^a$",
        "a*?",
        "a++",
        "a{2}{3}",
        "a*b*c*",
        "a?b?c?",
        "a{0,1}b{0,1}c{0,1}",
        r"(a)\1",
        r"\1",
        r"\b",
        r"\Z",
        "(?i)a",
        "a{,5}",
        "[--]",
        "[a~~]",
        "[a&&b]",
        "[^a||b]",
        r"[\&&]",
        r"[\--]",
        "a{0}",
        "a{5,2}",
        "a{256}",
        "a{2",
        "a}",
        "[a",
        "[]",
        "[z-a]",
        "[[a]]",
        "[a--b]",
        "*a",
        "a\\",
        "a" * 101,
    ],
)
def test_a_pattern_that_can_block_is_refused(bad: str) -> None:
    with pytest.raises(ValueError, match="pattern"):
        pattern.check_pattern(bad)


def test_the_slowest_pattern_is_fast() -> None:
    begin = time.process_time()
    for _ in range(3):
        assert not pattern.matches(r"[^\d]*[^\d]*" + "a{9}" * 20 + "b", "a" * 255)
    assert time.process_time() - begin < 1.0


async def test_a_pattern_covers_the_full_text(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "code", {**TEXT, "pattern": r"[A-Z]\d+"})
    await _change(env, agent.id, "code", "A12")
    for bad in ("A12x", "xA12", "A12\n"):
        assert await _refused(env, agent.id, "code", bad) == "invalid_value"
    body = {**TEXT, "pattern": "a", "initial": "b"}
    assert (await env.call(agent.id, "PUT", "/inputs/code", body))[0] == 400


# --------------------------------------------------------- the password


async def test_only_the_agent_sees_a_password(env: Env) -> None:
    agent = await env.machine_agent()
    word = "open-sesame-4711"
    await _put(env, agent.id, "pin", {**TEXT, "mode": "password"})
    [shown] = await env.inputs.overview(agent.id)
    assert (shown["value"], shown["value_set"]) == (None, False)
    await _change(env, agent.id, "pin", word)
    [shown] = await env.inputs.overview(agent.id)
    assert (shown["value"], shown["value_set"]) == (None, True)
    # HA and the agent get it.
    assert (await env.inputs.link_inputs(agent.id))[0]["value"] == word
    status, body = await env.call(agent.id, "GET", "/inbox?limit=10")
    assert status == 200
    [item] = [i for i in body["items"] if i["cause"] == "input"]
    assert item["data"]["data"]["value"] == word
    assert "value_set" not in item["data"]["data"]
    _, one = await env.call(agent.id, "GET", f"/inbox/{item['id']}")
    assert one["data"]["data"]["value"] == word
    # No other table holds it, so no page of the management API can show it.
    tables = await env.db("SELECT name FROM sqlite_master WHERE type = 'table'")
    for (name,) in tables:
        rows = await env.db(f'SELECT * FROM "{name}"')  # noqa: S608 - own names
        assert name == "managed_inputs" or word not in repr([tuple(r) for r in rows])
    # The input is no password now: the page would show the old one.
    made = await _put(env, agent.id, "pin", TEXT)
    assert made["value"] is None
    body = {**TEXT, "mode": "password", "initial": "x"}
    assert (await env.call(agent.id, "PUT", "/inputs/pin", body))[0] == 400


# ------------------------------------------------------ climate and fan

CLIMATE = {
    "name": "Heat",
    "platform": "climate",
    "hvac_modes": ["off", "heat", "auto"],
    "min_temp": 5,
    "max_temp": 25,
    "preset_modes": ["eco", "none"],
}
FAN = {
    "name": "Fan",
    "platform": "fan",
    "speed_count": 4,
    "preset_modes": ["sleep"],
    "oscillate": True,
    "direction": True,
}


async def _value(env: Env, agent_id: str, key: str) -> Any:
    [row] = [i for i in await env.inputs.link_inputs(agent_id) if i["key"] == key]
    return row["value"]


async def _set(env: Env, agent_id: str, key: str, value: Any) -> tuple[int, Any]:
    body = {"value": value}
    return await env.call(agent_id, "POST", f"/inputs/{key}/value", body)


async def test_a_patch_keeps_the_other_fields(env: Env) -> None:
    agent = await env.machine_agent()
    made = await _put(env, agent.id, "c", CLIMATE)
    assert made["value"] == {
        "hvac_mode": None,
        "target_temperature": None,
        "preset_mode": None,
        "current_temperature": None,
        "current_humidity": None,
        "hvac_action": None,
    }
    report = {"current_temperature": 18.5, "hvac_action": "idle", "hvac_mode": "heat"}
    assert (await _set(env, agent.id, "c", report))[0] == 200
    await _change(env, agent.id, "c", {"target_temperature": 21})
    # A report of the agent does not touch the target of the person.
    assert (await _set(env, agent.id, "c", {"current_temperature": 19}))[0] == 200
    await _change(env, agent.id, "c", {"preset_mode": "eco"})
    await _change(env, agent.id, "c", {"target_temperature": 21.5})
    same = {"target_temperature": 21.5, "preset_mode": "eco"}
    assert await _change(env, agent.id, "c", same) == {"status": "unchanged"}
    full = {
        "hvac_mode": "heat",
        "target_temperature": 21.5,
        "preset_mode": "eco",
        "current_temperature": 19,
        "current_humidity": None,
        "hvac_action": "idle",
    }
    assert await _value(env, agent.id, "c") == full
    [item] = await _waiting(env, agent.id, 3)
    assert item["data"]["data"]["value"] == full
    assert item["data"]["data"]["changes"] == same


async def test_a_person_and_the_agent_at_the_same_time(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "c", CLIMATE)
    await asyncio.gather(
        *(
            write
            for n in range(6, 16)
            for write in (
                _change(env, agent.id, "c", {"target_temperature": n}),
                _set(env, agent.id, "c", {"current_temperature": n}),
            )
        ),
        _change(env, agent.id, "c", {"hvac_mode": "heat"}),
        _set(env, agent.id, "c", {"preset_mode": "eco"}),
    )
    value = await _value(env, agent.id, "c")
    assert (value["hvac_mode"], value["preset_mode"]) == ("heat", "eco")
    assert None not in {value["target_temperature"], value["current_temperature"]}
    items = await _waiting(env, agent.id, 11)
    merged: dict[str, Any] = {}
    for item in items:
        merged |= item["data"]["data"]["changes"]
    target = value["target_temperature"]
    assert merged == {"hvac_mode": "heat", "target_temperature": target}


async def test_a_climate_turns_on_with_its_last_mode(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "c", CLIMATE)
    await _change(env, agent.id, "c", {"on": True})
    assert (await _value(env, agent.id, "c"))["hvac_mode"] == "heat"
    await _change(env, agent.id, "c", {"hvac_mode": "auto"})
    await _change(env, agent.id, "c", {"on": False})
    assert (await _value(env, agent.id, "c"))["hvac_mode"] == "off"
    await _change(env, agent.id, "c", {"on": True})
    assert (await _value(env, agent.id, "c"))["hvac_mode"] == "auto"
    assert await _change(env, agent.id, "c", {"on": True}) == {"status": "unchanged"}
    [item] = await _waiting(env, agent.id, 4)
    assert item["data"]["data"]["changes"] == {"hvac_mode": "auto"}
    bad = {"on": True, "hvac_mode": "heat"}
    assert await _refused(env, agent.id, "c", bad) == "invalid_value"
    await _put(env, agent.id, "h", {**CLIMATE, "hvac_modes": ["heat"]})
    assert await _refused(env, agent.id, "h", {"on": True}) == "invalid_value"


async def test_a_climate_refuses_a_bad_patch(env: Env) -> None:
    agent = await env.machine_agent()
    spec = {**CLIMATE, "target": "both", "target_humidity": True}
    await _put(env, agent.id, "c", spec)
    both: list[Any] = [
        None,
        21,
        {},
        {"colour": "red"},
        {"hvac_mode": None},
        {"hvac_mode": "cool"},
        {"target_temperature": 4.9},
        {"target_temperature": "20"},
        {"target_temperature": True},
        {"target_temperature": 10**400},
        {"target_temperature_low": 20, "target_temperature_high": 19},
        {"target_humidity": 45.5},
        {"target_humidity": 20},
        {"preset_mode": "boost"},
        {"fan_mode": "low"},
    ]
    before = await _value(env, agent.id, "c")
    for bad in both:
        assert await _refused(env, agent.id, "c", bad) == "invalid_value", bad
        if bad is not None:
            assert (await _set(env, agent.id, "c", bad))[0] == 400, bad
    # Only the agent reports. HA must not.
    for bad in ({"current_temperature": 20}, {"hvac_action": "idle"}):
        assert await _refused(env, agent.id, "c", bad) == "invalid_value"
        assert (await _set(env, agent.id, "c", bad))[0] == 200
    for bad in ({"hvac_action": "melting"}, {"current_humidity": 101}):
        assert (await _set(env, agent.id, "c", bad))[0] == 400
    assert await _value(env, agent.id, "c") == {
        **before,
        "current_temperature": 20,
        "hvac_action": "idle",
    }
    # One bound at a time must still make a valid range.
    await _change(env, agent.id, "c", {"target_temperature_high": 20})
    low = {"target_temperature_low": 21}
    assert await _refused(env, agent.id, "c", low) == "invalid_value"
    # Null clears a target.
    await _change(env, agent.id, "c", {"target_temperature_high": None})
    await _change(env, agent.id, "c", low)


@pytest.mark.parametrize(
    "bad",
    [
        {"hvac_modes": []},
        {"hvac_modes": ["heat", "heat"]},
        {"hvac_modes": ["hot"]},
        {"unit": "K"},
        {"min_temp": 30},
        {"max_temp": float("inf")},
        {"target_temp_step": 0},
        {"precision": 0.2},
        {"target": "all"},
        {"min_humidity": 100},
        {"preset_modes": ["a", "a"]},
        {"preset_modes": []},
        {"swing_modes": ["x" * 90 + str(n) for n in range(50)]},
        {"initial": {"hvac_mode": "heat"}},
    ],
)
def test_a_bad_climate_spec_fails(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        parse_spec({**CLIMATE, "key": "x", **bad})


async def test_all_climate_options_reach_the_link(env: Env) -> None:
    agent = await env.machine_agent()
    spec = {
        **CLIMATE,
        "unit": "°F",
        "min_temp": 45.0,
        "max_temp": 90.0,
        "target": "range",
        "target_temp_step": 0.5,
        "precision": 0.1,
        "target_humidity": True,
        "min_humidity": 20,
        "max_humidity": 80,
        "target_humidity_step": 5,
        "fan_modes": ["low"],
        "swing_modes": ["on"],
        "swing_horizontal_modes": ["left"],
    }
    await _put(env, agent.id, "c", spec)
    patch = {
        "hvac_mode": "heat",
        "target_temperature_low": 60,
        "target_temperature_high": 70.5,
        "target_humidity": 40,
        "preset_mode": "eco",
        "fan_mode": "low",
        "swing_mode": "on",
        "swing_horizontal_mode": "left",
    }
    await _change(env, agent.id, "c", patch)
    [row] = await env.inputs.link_inputs(agent.id)
    assert {k: row[k] for k in spec} == spec
    assert {k: row["value"][k] for k in patch} == patch
    made = await _put(
        env, agent.id, "d", {"name": "D", "platform": "climate", "hvac_modes": ["heat"]}
    )
    assert (made["min_temp"], made["max_temp"], made["unit"]) == (7, 35, "°C")


async def test_a_new_climate_spec_keeps_the_fields_that_fit(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "c", CLIMATE)
    await _change(env, agent.id, "c", {"hvac_mode": "auto", "target_temperature": 24})
    await _change(env, agent.id, "c", {"hvac_mode": "off"})
    spec = {**CLIMATE, "max_temp": 22, "hvac_modes": ["off", "heat"]}
    made = await _put(env, agent.id, "c", {**spec, "fan_modes": ["low"]})
    assert (made["value"]["hvac_mode"], made["user_name"]) == ("off", "Ann")
    assert made["value"]["target_temperature"] is None
    assert made["value"]["fan_mode"] is None
    # The last mode is gone, so ``on`` takes the first one.
    await _change(env, agent.id, "c", {"on": True})
    assert (await _value(env, agent.id, "c"))["hvac_mode"] == "heat"


async def test_a_new_unit_clears_each_temperature(env: Env) -> None:
    agent = await env.machine_agent()
    spec = {**CLIMATE, "target": "both", "min_temp": 5, "max_temp": 80}
    await _put(env, agent.id, "c", spec)
    temperatures = {
        "target_temperature": 21,
        "target_temperature_low": 20,
        "target_temperature_high": 22,
    }
    await _change(env, agent.id, "c", {**temperatures, "hvac_mode": "heat"})
    report = {"current_temperature": 20, "current_humidity": 40}
    await _set(env, agent.id, "c", report)
    made = await _put(env, agent.id, "c", {**spec, "unit": "°F"})
    value = made["value"]
    assert {value[k] for k in (*temperatures, "current_temperature")} == {None}
    assert (value["hvac_mode"], value["current_humidity"]) == ("heat", 40)


def _fan(value: Any, *patches: dict[str, Any], spec: Any = FAN) -> dict[str, Any]:
    parsed = parse_spec({**spec, "key": "f"})
    memory: Any = {}
    for patch in patches:
        change = changes.apply(parsed, value, memory, patch, "ha")
        value, memory = change.value, change.memory
    return {k: v for k, v in value.items() if v is not None}


@pytest.mark.parametrize(
    ("patches", "value"),
    [
        ([{"on": True}], {"on": True}),
        ([{"percentage": 40}], {"on": True, "percentage": 40}),
        ([{"percentage": 0}], {"on": False, "percentage": 0}),
        ([{"preset_mode": "sleep"}], {"on": True, "preset_mode": "sleep"}),
        (
            [{"percentage": 40}, {"on": True, "preset_mode": "sleep"}],
            {"on": True, "preset_mode": "sleep"},
        ),
        (
            [{"preset_mode": "sleep"}, {"percentage": 60}],
            {"on": True, "percentage": 60},
        ),
        ([{"percentage": 40}, {"on": False}], {"on": False, "percentage": 0}),
        (
            [{"percentage": 40}, {"on": False}, {"on": True}],
            {"on": True, "percentage": 40},
        ),
        (
            [{"preset_mode": "sleep"}, {"percentage": 0}, {"on": True}],
            {"on": True, "preset_mode": "sleep"},
        ),
        ([{"percentage": 40}, {"on": True}], {"on": True, "percentage": 40}),
        (
            [{"on": False, "percentage": 0}, {"oscillating": True}],
            {"on": False, "percentage": 0, "oscillating": True},
        ),
        (
            [{"percentage": 40}, {"direction": "reverse"}],
            {"on": True, "percentage": 40, "direction": "reverse"},
        ),
    ],
)
def test_the_rules_of_a_fan(patches: list[Any], value: dict[str, Any]) -> None:
    assert _fan(None, *patches) == value


async def test_a_fan_refuses_a_contradiction(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "f", FAN)
    for bad in (
        {"on": True, "percentage": 0},
        {"on": False, "percentage": 10},
        {"on": False, "preset_mode": "sleep"},
        {"percentage": 10, "preset_mode": "sleep"},
        {"percentage": 0, "preset_mode": "sleep"},
        {"percentage": 101},
        {"percentage": 10.5},
        {"percentage": None},
        {"direction": "left"},
        {"oscillating": 1},
        {"speed": 1},
    ):
        assert await _refused(env, agent.id, "f", bad) == "invalid_value", bad
        assert (await _set(env, agent.id, "f", bad))[0] == 400, bad
    simple = {"name": "S", "platform": "fan"}
    made = await _put(env, agent.id, "s", simple)
    assert made["value"] == {"on": None}
    assert await _refused(env, agent.id, "s", {"percentage": 10}) == "invalid_value"
    await _change(env, agent.id, "f", {"percentage": 50})
    await _change(env, agent.id, "f", {"oscillating": True})
    [item] = await _waiting(env, agent.id, 2)
    changed = {"on": True, "percentage": 50, "oscillating": True}
    assert item["data"]["data"]["changes"] == changed


@pytest.mark.parametrize("ends", ["error", "refused"])
async def test_a_refused_change_puts_back_the_exact_value(env: Env, ends: str) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "f", FAN)
    await _change(env, agent.id, "f", {"percentage": 40})
    await _change(env, agent.id, "f", {"on": False})
    read = "SELECT * FROM managed_inputs WHERE agent_id = ?"
    [before] = await env.db(read, agent.id)
    submit = env.inputs.submit

    async def broken(request: Any) -> Any:
        [now] = await env.db(read, agent.id)
        assert tuple(now) != tuple(before)
        raise StoreError("queue_full", "no") if ends == "refused" else RuntimeError

    env.inputs.submit = broken
    with pytest.raises((StoreError, RuntimeError)):
        await _change(env, agent.id, "f", {"preset_mode": "sleep"})
    [after] = await env.db(read, agent.id)
    assert tuple(after) == tuple(before)
    env.inputs.submit = submit
    await _change(env, agent.id, "f", {"on": True})
    assert (await _value(env, agent.id, "f"))["percentage"] == 40


def test_the_room_of_an_object_value_is_its_worst_case() -> None:
    wild = "\U0001f600" * 24
    spec = parse_spec(
        {**CLIMATE, "key": "x", "target": "both", "target_humidity": True}
        | {k: ["a", wild] for k in ("preset_modes", "fan_modes", "swing_modes")}
    )
    patch = dict.fromkeys(("preset_mode", "fan_mode", "swing_mode"), wild)
    low = {"target_temperature": 5.123456789012345, "current_humidity": 1 / 3}
    more = {"hvac_action": "preheating", "current_temperature": -1234.123456789012}
    value = changes.apply(spec, None, {}, patch | low | more, "agent").value
    assert len(json.dumps(value)) <= changes.value_room(spec)
    small = parse_spec({**FAN, "key": "x", "preset_modes": [wild]})
    value = changes.apply(small, None, {}, {"preset_mode": wild}, "agent").value
    assert len(json.dumps(value)) <= changes.value_room(small)


def test_the_room_of_a_climate_counts_the_escapes() -> None:
    """A short text of other letters can be longer in JSON than a long plain one."""
    plain, other = "a" * 64, "\u6f22" * 49
    modes = [plain, other]
    spec = parse_spec({**CLIMATE, "key": "x", "preset_modes": modes})
    assert isinstance(spec, ClimateSpec)
    room = climate.widest(spec)["preset_mode"]
    assert len(json.dumps(room)) >= len(json.dumps(other))


# ----------------------------------------------------------- to-do lists

TODO = {"name": "Chores", "platform": "todo"}


async def _items(env: Env, agent_id: str, key: str = "t") -> list[dict[str, Any]]:
    return list(await _value(env, agent_id, key))


async def _names(env: Env, agent_id: str) -> list[str]:
    return [i["summary"] for i in await _items(env, agent_id)]


async def _created(env: Env, agent_id: str, *names: str) -> list[str]:
    """The uids of new items that a person adds."""
    for name in names:
        operation = {"op": "create", "item": {"summary": name}}
        await _change(env, agent_id, "t", operation)
    return [i["uid"] for i in await _items(env, agent_id)]


async def test_each_to_do_change_reaches_the_agent(env: Env) -> None:
    agent = await env.machine_agent()
    made = await _put(env, agent.id, "t", TODO)
    assert (made["value"], len(made["features"])) == ([], 7)
    a, b, c = await _created(env, agent.id, "a", "b", "c")
    due = {"due": "2026-02-01T08:00:00+01:00", "description": "x\ny"}
    operations: list[dict[str, Any]] = [
        {"op": "update", "uid": a, "changes": {**due, "status": "completed"}},
        {"op": "move", "uid": c, "previous_uid": None},
        {"op": "move", "uid": c, "previous_uid": a},
        {"op": "delete", "uids": [a, b]},
    ]
    for operation in operations:
        await _change(env, agent.id, "t", operation)
    items = [i["data"]["data"] for i in await _waiting(env, agent.id, 7)]
    # Seven changes are seven items, in order, each with its person.
    assert [i["op"] for i in items] == [
        *["create"] * 3,
        "update",
        "move",
        "move",
        "delete",
    ]
    assert {i["user_name"] for i in items} == {"Ann"}
    assert all("value" not in i for i in items)
    changed = items[3]
    assert (changed["item"]["uid"], changed["item"]["summary"]) == (a, "a")
    assert changed["item"]["due"] == "2026-02-01T07:00:00+00:00"
    assert set(changed["changes"]) == {"due", "description", "status", "completed"}
    assert (items[5]["item"]["uid"], items[5]["previous_uid"]) == (c, a)
    assert [i["uid"] for i in items[6]["items"]] == [a, b]
    assert await _names(env, agent.id) == ["c"]


async def test_the_order_of_a_move(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "t", TODO)
    a, b, c = await _created(env, agent.id, "a", "b", "c")
    move = {"op": "move", "uid": a, "previous_uid": b}
    await _change(env, agent.id, "t", move)
    assert await _names(env, agent.id) == ["b", "a", "c"]
    assert await _change(env, agent.id, "t", move) == {"status": "unchanged"}
    await _change(env, agent.id, "t", {"op": "move", "uid": c, "previous_uid": None})
    assert await _names(env, agent.id) == ["c", "b", "a"]


async def test_a_bad_operation_changes_nothing(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "t", TODO)
    [a] = await _created(env, agent.id, "a")
    before = await _items(env, agent.id)
    bad: list[Any] = [
        None,
        [],
        {"op": "replace", "items": []},
        {"op": "clear"},
        {"op": ["create"]},
        {"op": "create"},
        {"op": "create", "item": {}},
        {"op": "create", "item": {"summary": ""}},
        {"op": "create", "item": {"summary": "x" * 256}},
        {"op": "create", "item": {"summary": "\ud800"}},
        {"op": "create", "item": {"summary": "x", "uid": "mine"}},
        {"op": "create", "item": {"summary": "x", "due": "2026-02-01T08:00:00"}},
        {"op": "create", "item": {"summary": "x", "description": "x" * 1001}},
        {"op": "create", "item": {"summary": "x", "status": "done"}},
        {"op": "update", "uid": a, "changes": {}},
        {"op": "update", "uid": a, "changes": {"summary": None}},
        {"op": "update", "uid": a, "changes": {"completed": None}},
        {"op": "update", "uid": "none", "changes": {"summary": "b"}},
        {"op": "delete", "uids": []},
        {"op": "delete", "uids": [a, "none"]},
        {"op": "delete", "uids": [[a]]},
        {"op": "move", "uid": a, "previous_uid": a},
        {"op": "move", "uid": a, "previous_uid": "none"},
        {"op": "delete", "uids": [a], "more": 1},
    ]
    for operation in bad:
        code = await _refused(env, agent.id, "t", operation)
        assert code == "invalid_value", operation
    assert await _items(env, agent.id) == before


@pytest.mark.parametrize("feature", ["create", "update", "delete", "move"])
async def test_a_person_has_only_the_features(env: Env, feature: str) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "t", TODO)
    a, _ = await _created(env, agent.id, "a", "b")
    operation = {
        "create": {"op": "create", "item": {"summary": "x"}},
        "update": {"op": "update", "uid": a, "changes": {"summary": "x"}},
        "delete": {"op": "delete", "uids": [a]},
        "move": {"op": "move", "uid": a, "previous_uid": None},
    }[feature]
    left = [f for f in ("create", "update", "delete", "move") if f != feature]
    await _put(env, agent.id, "t", {**TODO, "features": left})
    assert await _refused(env, agent.id, "t", operation) == "invalid_value"
    if feature == "update":
        return
    for field in (
        {"due": "2026-02-01"},
        {"due": "2026-02-01T00:00:00Z"},
        {"description": "x"},
    ):
        change = {"op": "update", "uid": a, "changes": field}
        assert await _refused(env, agent.id, "t", change) == "invalid_value"


async def test_the_agent_changes_single_items(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "t", {**TODO, "features": []})
    url = "/inputs/t/items"
    status, made = await env.call(agent.id, "POST", url, {"summary": "a"})
    assert (status, made["item"]["status"]) == (201, "needs_action")
    uid = made["item"]["uid"]
    done = {"status": "completed", "due": "2026-02-01"}
    status, body = await env.call(agent.id, "PATCH", f"{url}/{uid}", done)
    assert (status, body["item"]["due"]) == (200, "2026-02-01")
    assert times.parse_moment(body["item"]["completed"]) is not None
    open_again = {"status": "needs_action", "due": None}
    _, body = await env.call(agent.id, "PATCH", f"{url}/{uid}", open_again)
    assert body["item"] == made["item"]
    assert (await env.call(agent.id, "PATCH", f"{url}/{uid}", {"uid": "x"}))[0] == 400
    assert (await env.call(agent.id, "PATCH", f"{url}/{uid}", [1]))[0] == 400
    assert (await env.call(agent.id, "PATCH", f"{url}/x", {"summary": "b"}))[0] == 404
    assert (await env.call(agent.id, "DELETE", f"{url}/x"))[0] == 404
    assert (await env.call(agent.id, "DELETE", f"{url}/{uid}"))[0] == 204
    assert await _items(env, agent.id) == []
    await _put(env, agent.id, "n", NUMBER)
    status, _ = await env.call(agent.id, "POST", "/inputs/n/items", {"summary": "a"})
    assert status == 400
    # The agent gets no item for its own changes.
    assert await env.read(agent.id) == []


async def test_a_full_write_never_removes_a_new_item(env: Env) -> None:
    agent = await env.machine_agent()
    url = "/inputs/t/value"
    await _put(env, agent.id, "t", TODO)
    assert (await _set(env, agent.id, "t", [{"summary": "a"}]))[0] == 400
    body: dict[str, Any] = {"value": [{"summary": "a"}], "expected_value_at": None}
    status, first = await env.call(agent.id, "POST", url, body)
    assert status == 200
    # A person adds an item after the read of the agent.
    await _created(env, agent.id, "of the person")
    body = {"value": first["value"], "expected_value_at": first["value_at"]}
    status, answer = await env.call(agent.id, "POST", url, body)
    assert (status, answer["error"]["code"]) == (409, "conflict")
    assert await _names(env, agent.id) == ["a", "of the person"]
    # With a new read the write is good. A known uid keeps its item.
    _, read = await env.call(agent.id, "GET", "/inputs")
    row = read["inputs"][0]
    a, person = row["value"]
    body = {
        "value": [person, {"summary": "new"}, {**a, "status": "completed"}],
        "expected_value_at": row["value_at"],
    }
    status, answer = await env.call(agent.id, "POST", url, body)
    assert (status, [i["summary"] for i in answer["value"]]) == (
        200,
        ["of the person", "new", "a"],
    )
    assert answer["value"][0] == person
    assert answer["value"][2]["completed"] is not None
    body["expected_value_at"] = answer["value_at"]
    wrong: list[Any] = [[person] * 2, [{**person, "uid": "x"}], ["a"], None, [{}]]
    for bad in wrong:
        status, _ = await env.call(agent.id, "POST", url, {**body, "value": bad})
        assert status == 400, bad


async def test_a_to_do_list_has_its_limits(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "t", TODO)
    body: dict[str, Any] = {"expected_value_at": None}
    many = [{"summary": "x"}] * 201
    large = [{"summary": "é" * 250, "description": "é" * 1000}] * 30
    for value in (many, large):
        status, _ = await env.call(
            agent.id, "POST", "/inputs/t/value", {**body, "value": value}
        )
        assert status == 400
    status, _ = await env.call(
        agent.id, "POST", "/inputs/t/value", {**body, "value": many[:200]}
    )
    assert status == 200
    create = {"op": "create", "item": {"summary": "y"}}
    assert await _refused(env, agent.id, "t", create) == "invalid_value"
    # Each list counts at its largest size, so the lists always fit the link.
    codes = []
    for n in range(17):
        status, answer = await env.call(agent.id, "PUT", f"/inputs/l{n}", TODO)
        codes.append(answer["error"]["code"] if status == 413 else status)
    assert codes[0] == 201
    assert codes[-1] == "outputs_too_large"


async def test_a_new_to_do_spec_keeps_each_item(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "t", TODO)
    await _created(env, agent.id, "a", "b")
    made = await _put(env, agent.id, "t", {**TODO, "name": "New", "features": []})
    assert [i["summary"] for i in made["value"]] == ["a", "b"]


# ---------------------------------------------- read-only fan and to-do


async def test_a_read_only_fan(env: Env) -> None:
    agent = await env.machine_agent()
    row = await _output(env, agent.id, "f", **FAN)
    assert (row["speed_count"], row["value"]) == (4, None)
    status, row = await _publish(env, agent.id, "f", value={"percentage": 30})
    assert (status, row["value"]) == (
        200,
        {
            "on": True,
            "percentage": 30,
            "preset_mode": None,
            "oscillating": None,
            "direction": None,
        },
    )
    # A write gives the full value.
    status, row = await _publish(env, agent.id, "f", value={"on": False})
    assert (row["value"]["on"], row["value"]["percentage"]) == (False, 0)
    status, answer = await env.call(
        agent.id, "POST", "/outputs/f/value", {"value": row["value"]}
    )
    assert (status, answer["changed"]) == (200, False)
    refused: list[Any] = [{"on": True, "percentage": 0}, {"speed": 1}, {}, "on"]
    for bad in refused:
        assert (await _publish(env, agent.id, "f", value=bad))[0] == 400
    attributes = {"percentage": 1}
    status, _ = await _publish(
        env, agent.id, "f", value={"on": True}, attributes=attributes
    )
    assert status == 400
    # A sensor of an existing agent can have this attribute.
    await _output(env, agent.id, "s", **SENSOR)
    status, _ = await _publish(env, agent.id, "s", value="x", attributes=attributes)
    assert status == 200


async def test_a_read_only_to_do_list(env: Env) -> None:
    agent = await env.machine_agent()
    await _output(env, agent.id, "t", **TODO)
    items = [
        {"summary": "a"},
        {"summary": "a", "due": "2026-02-01"},
        {"summary": "b", "uid": "mine", "status": "completed"},
    ]
    status, row = await _publish(env, agent.id, "t", value=items)
    uids = [i["uid"] for i in row["value"]]
    assert (status, len(set(uids)), uids[2]) == (200, 3, "mine")
    # The same list is a confirmation: the uids are the same.
    body = {"value": items}
    status, answer = await env.call(agent.id, "POST", "/outputs/t/value", body)
    assert (status, answer["changed"]) == (200, False)
    bad: list[Any] = [
        [{"summary": "a", "uid": "x"}] * 2,
        [{"summary": "a", "uid": ""}],
        [{"summary": "a", "completed": "2026-02-01T00:00:00Z"}],
        [{"summary": "a"}] * 201,
        [1],
        {"summary": "a"},
    ]
    for value in bad:
        assert (await _publish(env, agent.id, "t", value=value))[0] == 400
    # The history has the short form. The page still knows that HA has a value.
    [item] = await _outputs(env).overview(agent.id)
    assert item["last"]["value"] == {"items": 3, "open": 2}
    assert len(item["value"]) == 3


# ------------------------------------------------ events and trackers

BELL = {"name": "Bell", "platform": "event", "event_types": ["ring"]}


@pytest.mark.parametrize(
    ("code", "status", "found"),
    [
        (None, 200, None),
        ("ha_unavailable", 503, "ha_unavailable"),
        ("not_ready", 503, "not_ready"),
        ("delivery_unknown", 504, "delivery_unknown"),
        ("entity_disabled", 409, "entity_disabled"),
        ("unknown_output", 404, "not_found"),
        ("invalid_event", 400, "bad_request"),
    ],
)
async def test_the_route_of_an_event(
    env: Env, code: str | None, status: int, found: str | None
) -> None:
    agent = await env.machine_agent()
    await _output(env, agent.id, "bell", **BELL)
    sent: list[dict[str, Any]] = []

    async def send(_agent_id: str, event: dict[str, Any], _prepare: Any) -> None:
        sent.append(event)
        if code is not None:
            raise StoreError(code, "no")

    _outputs(env).send_event = send
    for _ in range(2):
        got, answer = await env.call(
            agent.id, "POST", "/outputs/bell/value", {"value": "ring"}
        )
        assert got == status
        assert (answer["changed"] if found is None else answer["error"]["code"]) == (
            found or True
        )
    assert len(sent) == 2
    # The bulk route fires nothing.
    body = {"values": {"bell": "ring"}}
    assert (await env.call(agent.id, "POST", "/outputs/values", body))[0] == 400
    assert (await _publish(env, agent.id, "bell", available=False))[0] == 200
    assert len(sent) == 2


async def test_a_device_tracker(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")
    agent = await env.machine_agent()
    tracker = {"name": "Van", "platform": "device_tracker"}
    row = await _output(env, agent.id, "van", **tracker)
    assert row["source_type"] == "gps"
    position = {"latitude": 12.345678, "longitude": -98.765432}
    status, row = await _publish(env, agent.id, "van", value=position)
    assert (status, row["value"]) == (200, {**position, "accuracy": 0})
    good: list[Any] = [{"in_zones": ["zone.home"]}, {"in_zones": []}, None]
    for value in good:
        status, row = await _publish(env, agent.id, "van", value=value)
        assert (status, row["value"]) == (200, value)
    bad: list[Any] = [
        {},
        {"latitude": 1},
        {"latitude": 91, "longitude": 0},
        {"latitude": 1, "longitude": 181},
        {"latitude": 1, "longitude": 1, "accuracy": -1},
        {"latitude": 1, "longitude": True},
        {**position, "in_zones": []},
        {"in_zones": ["home"]},
        {"in_zones": ["zone.a", "zone.a"]},
        {"in_zones": [1]},
        {"in_zones": [f"zone.z{n}" for n in range(21)]},
        "home",
    ]
    for value in bad:
        assert (await _publish(env, agent.id, "van", value=value))[0] == 400, value
    attributes = {"latitude": 1}
    status, _ = await _publish(env, agent.id, "van", value=None, attributes=attributes)
    assert status == 400
    # The position is in no log and in no history.
    await _publish(env, agent.id, "van", value=position)
    history = await env.db("SELECT value FROM output_writes")
    assert {r[0] for r in history} == {None}
    assert "12.345678" not in caplog.text
    [item] = await _outputs(env).overview(agent.id)
    assert (item["last"]["value"], item["value"]) == (
        None,
        {**position, "accuracy": 0},
    )
    status, _ = await env.call(
        agent.id, "PUT", "/outputs/van", {**tracker, "source_type": "wifi"}
    )
    assert status == 400


# ------------------------------------------------------- half characters


@pytest.mark.parametrize("half", ["a\ud800b", "\udfff", "\ud83d"])
async def test_a_text_with_half_a_character_is_refused(env: Env, half: str) -> None:
    """Each text of the agent and of HA. Never an HTTP 500."""
    agent = await env.machine_agent()

    async def no(method: str, path: str, body: Any) -> None:
        status, answer = await env.call(agent.id, method, path, body)
        assert (status, answer["error"]["code"]) == (400, "bad_request"), body

    await _output(env, agent.id, "s", **SENSOR)
    await _output(env, agent.id, "d", **SENSOR, device_class="date")
    await _output(env, agent.id, "l", **TODO)
    await _output(env, agent.id, "f", **FAN)
    for key, value in {
        "s": half,
        "d": half,
        "l": [{"summary": half}],
        "f": {"preset_mode": half},
    }.items():
        await no("POST", f"/outputs/{key}/value", {"value": value})
        await no("POST", "/outputs/values", {"values": {key: value}})
    for attributes in ({"a": half}, {"a": [{"b": half}]}, {"a": {half: 1}}, {half: 1}):
        await no("POST", "/outputs/s/value", {"value": "x", "attributes": attributes})
    for more in ({"name": half}, {"unit": half}, {"attribution": half}, {half: 1}):
        await no("PUT", "/outputs/s", {**SENSOR, **more})
    enum = {**SENSOR, "device_class": "enum", "options": [half]}
    await no("PUT", "/outputs/e", enum)
    device = {"name": "D", "manufacturer": half}
    await no("PUT", "/outputs/devices/d", device)
    specs: dict[str, tuple[dict[str, Any], Any]] = {
        "text": (TEXT, half),
        "select": ({"name": "S", "platform": "select", "options": ["a"]}, half),
        "date": (DATE, half),
        "datetime": (MOMENT, half),
        "climate": (CLIMATE, {"preset_mode": half}),
        "fan": (FAN, {half: 1}),
        "todo": (TODO, {"op": "create", "item": {"summary": half}}),
        "number": (NUMBER, half),
    }
    for key, (spec, value) in specs.items():
        await no("PUT", f"/inputs/{key}", {**spec, "name": half})
        await _put(env, agent.id, key, spec)
        assert await _refused(env, agent.id, key, value) == "invalid_value", key
        await no("POST", f"/inputs/{key}/value", {"value": value})
    await no("PUT", "/inputs/text", {**TEXT, "pattern": half})
    for item in ({"summary": half}, {"summary": "a", "description": half}, {half: 1}):
        await no("POST", "/inputs/todo/items", item)
    uid = {"op": "delete", "uids": [half]}
    assert await _refused(env, agent.id, "todo", uid) == "invalid_value"


# --------------------------------------------------- an older integration


def test_the_revision_of_the_integration() -> None:
    assert [integration_revision(h) for h in (None, "21", "x", "-1", "2 1", "")] == [
        0,
        21,
        0,
        0,
        0,
        0,
    ]


def test_an_older_integration_gets_no_new_kind_and_keeps_the_others() -> None:
    sensor = {"key": "a", "platform": "sensor", "device_class": None}
    outputs = [
        sensor,
        {**sensor, "device_class": "timestamp"},
        {**sensor, "device_class": "date"},
        {**sensor, "device_class": "uptime", "value": "2026-01-01T00:00:00+00:00"},
        {**sensor, "state_class": "measurement_angle"},
        {"key": "e", "platform": "event"},
    ]
    inputs = [{"key": "b", "platform": "button"}, {"key": "d", "platform": "date"}]
    agent = {"id": "1", "outputs": outputs, "inputs": inputs, "devices": []}
    old = {"id": "1", "outputs": outputs[:1], "inputs": inputs[:1], "devices": []}
    message: dict[str, Any] = {"type": "agent", "agent": agent}
    hello: dict[str, Any] = {"type": "hello", "agents": [agent, {"id": "2"}]}
    assert for_revision(message, 22) is message
    assert for_revision(message, 21) == message
    assert for_revision(message, 20)["agent"] == old
    assert for_revision(hello, 0)["agents"] == [old, {"id": "2"}]
    # The original stays: another connection gets it.
    assert message["agent"]["outputs"] == outputs


async def test_a_put_warns_about_an_older_integration(env: Env) -> None:
    agent = await env.machine_agent()
    assert "warning" not in await _put(env, agent.id, "day", DATE)
    env.inputs.integration_revision = lambda: 20
    made = await _put(env, agent.id, "day", DATE)
    assert made["warning"]["code"] == "integration_too_old"
    away = {"name": "Away", "platform": "switch"}
    assert "warning" not in await _put(env, agent.id, "away", away)


# ------------------------------------------------------ existing agents


async def test_an_old_spec_stays_the_same_spec(env: Env) -> None:
    """An agent sends its specs at each start. The stored form of an old spec
    has no new field, so the ``PUT`` changes nothing."""
    agent = await env.machine_agent()
    old: dict[str, dict[str, Any]] = {
        "text": {"name": "N", "platform": "text"},
        "number": {"name": "T", "platform": "number", "min": 1, "max": 5},
    }
    stored: dict[str, dict[str, Any]] = {
        "text": {**old["text"], "inbox": "default", "min": 0, "max": 100},
        "number": {
            **old["number"],
            "inbox": "default",
            "step": 1.0,
            "mode": "auto",
            "min": 1.0,
            "max": 5.0,
        },
    }
    for key, spec in old.items():
        await _put(env, agent.id, key, spec)
    rows = await env.db(
        "SELECT key, spec FROM managed_inputs WHERE agent_id = ?", agent.id
    )
    assert {k: json.loads(s) for k, s in rows} == {
        k: {**s, "key": k} for k, s in stored.items()
    }


async def test_a_simple_change_has_no_changes_field(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "day", DATE)
    await _change(env, agent.id, "day", "2026-02-01")
    await _change(env, agent.id, "day", "2026-02-02")
    [item] = await _waiting(env, agent.id, 2)
    assert item["data"]["data"]["value"] == "2026-02-02"
    assert "changes" not in item["data"]["data"]


def test_the_command_takes_an_object_with_a_bound() -> None:
    from hagent_app.link.protocol import LinkError  # noqa: PLC0415

    message = {"agent_id": "a", "key": "k"}
    assert parse_input({**message, "value": {"on": True}}).value == {"on": True}
    for bad in ([1], {"a": "x" * 70_000}):
        with pytest.raises(LinkError):
            parse_input({**message, "value": bad})


RECREATED = {
    "platform": "climate",
    "name": "It",
    "hvac_modes": ["off", "heat"],
    "preset_modes": ["a"],
    "min_temp": 5,
    "max_temp": 30,
}


async def _last(env: Env, agent_id: str) -> dict[str, Any]:
    """The change in the newest item of the agent."""
    data: dict[str, Any] = (await env.read(agent_id, limit=100))[-1]["data"]["data"]
    return data


async def test_an_input_that_was_made_again_does_not_merge(env: Env) -> None:
    for spec, patch in (
        ({"platform": "fan", "name": "It"}, {"on": True}),
        (RECREATED, {"hvac_mode": "heat"}),
    ):
        agent = await env.machine_agent(name=spec["platform"])
        await _put(env, agent.id, "it", RECREATED)
        await _change(env, agent.id, "it", {"preset_mode": "a"})
        await env.call(agent.id, "DELETE", "/inputs/it")
        await _put(env, agent.id, "it", spec)
        await _change(env, agent.id, "it", patch)
        items = await env.read(agent.id, limit=100)
        assert [i["data"]["data"]["changes"] for i in items] == [
            {"preset_mode": "a"},
            patch,
        ]
        # The agent sees the key only.
        assert items[0]["data"]["trigger"] == {"input": "it"}


async def test_the_changes_of_a_merged_item_have_the_values_of_now(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "it", RECREATED)
    await _change(env, agent.id, "it", {"target_temperature": 20})
    await _set(env, agent.id, "it", {"target_temperature": 25})
    await _change(env, agent.id, "it", {"preset_mode": "a"})
    # A field that the new spec does not have goes away.
    await _put(env, agent.id, "it", {**RECREATED, "preset_modes": None})
    await _change(env, agent.id, "it", {"hvac_mode": "heat"})
    data = await _last(env, agent.id)
    assert data["changes"] == {"target_temperature": 25, "hvac_mode": "heat"}
    assert data["value"]["target_temperature"] == 25


@pytest.mark.parametrize(
    ("group", "spec", "field"),
    [
        ("outputs", {"platform": "event"}, "event_types"),
        ("outputs", {"platform": "fan"}, "preset_modes"),
        ("inputs", {"platform": "fan"}, "preset_modes"),
        ("inputs", {"platform": "light"}, "effects"),
        *(
            ("inputs", RECREATED, field)
            for field in (
                "preset_modes",
                "fan_modes",
                "swing_modes",
                "swing_horizontal_modes",
            )
        ),
    ],
)
async def test_a_list_of_modes_has_at_most_50(
    env: Env, group: str, spec: dict[str, Any], field: str
) -> None:
    agent = await env.machine_agent()
    modes = [f"m{n}" for n in range(51)]
    for count, status in ((51, 400), (50, 201)):
        body = {**spec, "name": "It", field: modes[:count]}
        got, answer = await env.call(agent.id, "PUT", f"/{group}/it", body)
        assert got == status, answer


async def test_a_link_with_no_valid_host_is_refused(env: Env) -> None:
    agent = await env.machine_agent()
    for host, status in (("xn--", 400), ("bücher.example", 201), ("[::1]:80", 200)):
        body = {"name": "D", "configuration_url": f"https://{host}/"}
        got, _ = await env.call(agent.id, "PUT", "/outputs/devices/d", body)
        assert got == status, host


def test_an_old_integration_keeps_an_uptime_sensor_with_no_value() -> None:
    row = {"key": "up", "platform": "sensor", "device_class": "uptime", "value": None}
    timed = {**row, "value": "2026-02-28T00:00:00+00:00"}
    agent = {"outputs": [row, timed], "inputs": []}
    sent = for_revision({"type": "agent", "agent": agent}, 0)
    assert sent["agent"]["outputs"] == [row]
    # The agent still learns that a value will not show.
    assert old_warning("outputs", row, 0) is not None


async def test_a_password_has_no_first_value(env: Env) -> None:
    """The spec is not secret: the management API shows it."""
    agent = await env.machine_agent()
    spec = {"name": "Code", "platform": "text", "initial": "first-secret"}
    body = {**spec, "mode": "password"}
    assert (await env.call(agent.id, "PUT", "/inputs/code", body))[0] == 400
    # A text with a first value cannot become a password with it either.
    assert (await env.call(agent.id, "PUT", "/inputs/code", spec))[0] == 201
    assert (await env.call(agent.id, "PUT", "/inputs/code", body))[0] == 400


@pytest.mark.parametrize("half", ["\ud800", "a\udfff"])
async def test_half_a_character_in_an_event_or_a_tracker(env: Env, half: str) -> None:
    agent = await env.machine_agent()
    await _output(env, agent.id, "bell", **BELL)
    await _output(env, agent.id, "van", name="Van", platform="device_tracker")
    sent: list[Any] = []

    async def send(_agent_id: str, event: dict[str, Any], _prepare: Any) -> None:
        sent.append(event)

    _outputs(env).send_event = send
    bad: list[tuple[str, str, Any]] = [
        ("PUT", "/outputs/b", {**BELL, "event_types": [half]}),
        ("POST", "/outputs/bell/value", {"value": half}),
        ("POST", "/outputs/bell/value", {"value": "ring", "attributes": {"a": half}}),
        ("POST", "/outputs/bell/value", {"value": "ring", "attributes": {half: 1}}),
        (
            "POST",
            "/outputs/bell/value",
            {"value": "ring", "attributes": {"a": [{half: 1}]}},
        ),
        ("POST", "/outputs/van/value", {"value": {"in_zones": [half]}}),
        ("POST", "/outputs/van/value", {"value": {"in_zones": [f"zone.{half}"]}}),
        ("POST", "/outputs/van/value", {"value": {half: 1}}),
    ]
    for method, path, body in bad:
        status, answer = await env.call(agent.id, method, path, body)
        assert (status, answer["error"]["code"]) == (400, "bad_request"), body
    assert sent == []


# -------------------------------------------------------- the option table

ANY = {
    "name": "It",
    "icon": "mdi:cog",
    "device": "box",
    "enabled_default": False,
    "visible_default": False,
    "attribution": "Data of a test",
}
ANY_INPUT = {
    **ANY,
    "inbox": "people",
    "assumed_state": True,
    "entity_category": "config",
}
ANY_OUTPUT = {**ANY, "entity_category": "diagnostic"}
ALL_FAN = {
    "speed_count": 4,
    "preset_modes": ["eco"],
    "oscillate": True,
    "direction": True,
}
ALL_CLIMATE = {
    "hvac_modes": ["off", "heat_cool"],
    "unit": "°F",
    "target": "both",
    "min_temp": 41,
    "max_temp": 86,
    "target_temp_step": 0.5,
    "precision": 0.1,
    "target_humidity": True,
    "min_humidity": 20,
    "max_humidity": 80,
    "target_humidity_step": 5,
    "preset_modes": ["eco"],
    "fan_modes": ["low"],
    "swing_modes": ["on"],
    "swing_horizontal_modes": ["wide"],
}
ENERGY = {"unit": "Wh", "device_class": "energy", "state_class": "total"}
# Together, the specs of one kind have each of its options.
FULL_INPUTS: list[dict[str, Any]] = [
    {"platform": "button", "device_class": "restart"},
    {"platform": "select", "options": ["a", "b"], "initial": "b"},
    {
        "platform": "number",
        "min": 1,
        "max": 9,
        "step": 0.5,
        "unit": "°C",
        "mode": "box",
        "device_class": "temperature",
        "initial": 2,
    },
    {
        "platform": "text",
        "min": 2,
        "max": 4,
        "mode": "text",
        "pattern": "[a-z]+",
        "initial": "abc",
    },
    {"platform": "text", "mode": "password"},
    {"platform": "switch", "device_class": "outlet", "initial": True},
    {"platform": "date", "initial": "2026-02-01"},
    {"platform": "time", "initial": "07:30:00"},
    {"platform": "datetime", "initial": "2026-02-01T07:30:00+00:00"},
    {"platform": "climate", **ALL_CLIMATE},
    {"platform": "fan", **ALL_FAN},
    {
        "platform": "light",
        "color_modes": ["color_temp", "rgbww", "white"],
        "min_color_temp_kelvin": 2200,
        "max_color_temp_kelvin": 6000,
        "effects": ["off", "candle"],
        "transition": True,
        "flash": True,
    },
    {"platform": "todo", "features": ["create", "move"]},
]
FULL_OUTPUTS: list[dict[str, Any]] = [
    {
        "platform": "sensor",
        **ENERGY,
        "suggested_display_precision": 1,
        "suggested_unit": "kWh",
    },
    {"platform": "sensor", "options": ["a", "b"], "device_class": "enum"},
    {"platform": "binary_sensor", "device_class": "door"},
    {"platform": "fan", **ALL_FAN},
    {"platform": "todo"},
    {"platform": "event", "event_types": ["ring"], "device_class": "doorbell"},
    {"platform": "image"},
    {"platform": "device_tracker", "source_type": "bluetooth_le"},
]
FULL_DEVICE = {
    "name": "Box",
    "suggested_area": "Attic",
    "model": "M",
    "manufacturer": "Maker",
    "model_id": "M-1",
    "sw_version": "1.2",
    "hw_version": "B",
    "serial_number": "42",
    "configuration_url": "https://example.com/box",
}


@pytest.mark.parametrize(
    ("group", "spec"),
    [
        *(("inputs", {**ANY_INPUT, **s}) for s in FULL_INPUTS),
        *(("outputs", {**ANY_OUTPUT, **s}) for s in FULL_OUTPUTS),
    ],
    ids=lambda v: v if isinstance(v, str) else v["platform"],
)
async def test_each_option_reaches_the_agent_and_the_link(
    env: Env, group: str, spec: dict[str, Any]
) -> None:
    agent = await env.machine_agent()
    status, _ = await env.call(agent.id, "PUT", "/outputs/devices/box", FULL_DEVICE)
    assert status == 201
    status, row = await env.call(agent.id, "PUT", f"/{group}/it", spec)
    assert (status, {k: row.get(k) for k in spec}) == (201, spec)
    _, listed = await env.call(agent.id, "GET", f"/{group}")
    [row] = listed[group]
    assert {k: row.get(k) for k in spec} == spec
    assert env.machine.outputs is not None
    if group == "inputs":
        [sent] = await env.inputs.link_inputs(agent.id)
    else:
        [sent] = await env.machine.outputs.link_outputs(agent.id)
    # The first value and the inbox are for the app only.
    want = {k: v for k, v in spec.items() if k not in {"initial", "inbox"}}
    assert {k: sent.get(k) for k in want} == want
    [device] = await env.machine.outputs.link_devices(agent.id)
    assert {k: device.get(k) for k in FULL_DEVICE} == FULL_DEVICE


def test_the_specs_above_have_each_option() -> None:
    inputs = {s: set(m.model_fields) for s, m in _input_models().items()}
    outputs = {s: set(m.model_fields) for s, m in output_spec._MODELS.items()}
    # One model has the options of both sensors.
    outputs["binary_sensor"] = {*ANY_OUTPUT, "device_class", "platform", "key"}
    for models, common, specs in (
        (inputs, ANY_INPUT, FULL_INPUTS),
        (outputs, ANY_OUTPUT, FULL_OUTPUTS),
    ):
        for platform, fields in models.items():
            used = {"key", *common}
            for spec in specs:
                used |= set(spec) if spec["platform"] == platform else set()
            assert used == fields, platform
    assert {"key", *FULL_DEVICE} == set(output_spec.DeviceSpec.model_fields)


def _input_models() -> dict[str, Any]:
    models = get_args(get_args(input_spec.InputSpec.__value__)[0])
    return {get_args(m.model_fields["platform"].annotation)[0]: m for m in models}


def test_the_option_table_has_each_field_and_each_kind() -> None:
    """``docs/ha-entities.md`` names each kind and each field of each spec."""
    text = (Path(__file__).parents[3] / "docs" / "ha-entities.md").read_text()
    # The fields that are no option of HA.
    own = {"key", "platform", "inbox"}
    inputs = _input_models()
    models = [*output_spec._MODELS.values(), *inputs.values()]
    for model in [*models, output_spec.DeviceSpec]:
        for field in set(model.model_fields) - own:
            assert f"`{field}`" in text, (model.__name__, field)
    for platform in {*output_spec._MODELS, *inputs}:
        assert f"`{platform}`" in text, platform
