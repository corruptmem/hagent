"""TASK-272: the kinds of managed inputs and outputs that TASK-272 adds, and the
rules that they share.

As in ``test_machine_inputs.py``, each test plays a machine agent over its
socket, with the real router, harness and inbox.
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from hagent_app.entities import pattern, times, units
from hagent_app.inputs.spec import InputValueError, check_value, parse_spec
from hagent_app.link.protocol import for_revision, integration_revision, parse_input
from hagent_app.outputs import OutputsComponent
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
        {**sensor, "device_class": "uptime"},
        {**sensor, "state_class": "measurement_angle"},
        {"key": "e", "platform": "event"},
    ]
    inputs = [{"key": "b", "platform": "button"}, {"key": "d", "platform": "date"}]
    agent = {"id": "1", "outputs": outputs, "inputs": inputs, "devices": []}
    old = {"id": "1", "outputs": outputs[:1], "inputs": inputs[:1], "devices": []}
    message: dict[str, Any] = {"type": "agent", "agent": agent}
    hello: dict[str, Any] = {"type": "hello", "agents": [agent, {"id": "2"}]}
    assert for_revision(message, 21) is message
    assert for_revision(message, 20)["agent"] == old
    assert for_revision(hello, 0)["agents"] == [old, {"id": "2"}]
    # The original stays: another connection gets it.
    assert message["agent"]["outputs"] == outputs


async def test_a_put_warns_about_an_older_integration(env: Env) -> None:
    agent = await env.machine_agent()
    assert "warning" not in await _put(env, agent.id, "day", DATE)
    env.inputs.integration_too_old = lambda: True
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
