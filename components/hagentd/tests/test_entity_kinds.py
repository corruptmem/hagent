"""TASK-272: the kinds of managed inputs and outputs that TASK-272 adds, and the
rules that they share.

As in ``test_machine_inputs.py``, each test plays a machine agent over its
socket, with the real router, harness and inbox.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from hagent_app.entities import times
from hagent_app.inputs.spec import InputValueError, check_value, parse_spec
from hagent_app.link.protocol import for_revision, integration_revision, parse_input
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
