"""Tests of the run duration sensors of an agent (TASK-153, link revision 10).

The tests use a real HA Core instance in memory and ``FakeApp``, a fake
link server. No test needs a live HA instance or the real app.
"""

from __future__ import annotations

from typing import Any

from custom_components.hagent.const import DOMAIN
from homeassistant.components.sensor import (
    ATTR_STATE_CLASS,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNKNOWN,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import FakeApp, agent, setup_entry, wait_for

AGENT = "agent-1"
CODE = "agent-2"

TURN = {
    "invocation_id": "code-agent-2-7",
    "kind": "chat+schedule",
    "status": "ok",
    "duration_s": 31.5,
    "ended_at": "2026-01-01T08:06:00+00:00",
    "count": 7,
    "mean_s": 20.25,
    "p95_s": 40.0,
}


def find(hass: HomeAssistant, key: str, agent_id: str = AGENT) -> str | None:
    return er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{agent_id}_{key}")


def current(hass: HomeAssistant, key: str, agent_id: str = AGENT) -> Any:
    eid = find(hass, key, agent_id)
    assert eid is not None, key
    found = hass.states.get(eid)
    assert found is not None, eid
    return found


async def test_the_last_run_sensor_shows_the_duration_and_figures(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """AC1, AC2: a duration sensor in seconds with long-term statistics, and
    the kind, the end time and the rolling figures as attributes. A pipeline
    agent has no turn sensor."""
    fake_app.revision = 10
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: find(hass, "last_invocation_duration") is not None)
    run = current(hass, "last_invocation_duration")
    assert float(run.state) == 2.4
    assert run.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.DURATION
    assert run.attributes[ATTR_STATE_CLASS] == SensorStateClass.MEASUREMENT
    assert run.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfTime.SECONDS
    assert run.attributes["kind"] == "schedule"
    assert run.attributes["ended_at"] == "2026-01-01T08:00:00+00:00"
    assert (run.attributes["mean_s"], run.attributes["p95_s"]) == (2.1, 3.8)
    assert run.attributes["count"] == 42
    assert find(hass, "last_turn_duration") is None

    later = dict(agent()["last_invocation"], duration_s=5.0, kind="event")
    await fake_app.push({"type": "agent", "agent": agent(last_invocation=later)})
    await wait_for(
        hass, lambda: current(hass, "last_invocation_duration").state == "5.0"
    )
    assert current(hass, "last_invocation_duration").attributes["kind"] == "event"


async def test_a_code_agent_has_a_separate_turn_sensor(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """AC3: the turn duration of a code agent is a second sensor."""
    fake_app.revision = 10
    fake_app.agents.append(
        agent(id=CODE, name="Coder", blocked=[], last_invocation=None, last_turn=TURN)
    )
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: find(hass, "last_turn_duration", CODE) is not None)
    turn = current(hass, "last_turn_duration", CODE)
    assert float(turn.state) == 31.5
    assert turn.attributes["kind"] == "chat+schedule"
    assert turn.attributes[ATTR_STATE_CLASS] == SensorStateClass.MEASUREMENT
    assert current(hass, "last_invocation_duration", CODE).state == STATE_UNKNOWN


async def test_an_older_app_gives_unknown_durations(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """AC4: an app before revision 10 sends no duration fields. The sensors
    exist and show unknown."""
    old = agent(blocked=[])
    del old["last_invocation"]
    fake_app.agents = [old]
    fake_app.revision = 9
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: find(hass, "last_turn_duration") is not None)
    assert current(hass, "last_invocation_duration").state == STATE_UNKNOWN
    assert current(hass, "last_turn_duration").state == STATE_UNKNOWN
    assert current(hass, "status").state == "idle"
