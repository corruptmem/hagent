"""Tests of the open pins sensor of a code agent (TASK-158, link revision 11).

The tests use a real HA Core instance in memory and ``FakeApp``, a fake
link server. No test needs a live HA instance or the real app.
"""

from __future__ import annotations

from typing import Any

from custom_components.hagent.const import DOMAIN
from homeassistant.components.sensor import ATTR_STATE_CLASS, SensorStateClass
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import FakeApp, agent, setup_entry, wait_for

AGENT = "agent-1"
CODE = "agent-2"


def find(hass: HomeAssistant, agent_id: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{agent_id}_open_pins"
    )


def current(hass: HomeAssistant, agent_id: str = CODE) -> Any:
    eid = find(hass, agent_id)
    assert eid is not None
    found = hass.states.get(eid)
    assert found is not None, eid
    return found


async def test_a_code_agent_shows_its_open_pins(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """The count is the state, the titles are an attribute, and a new
    snapshot updates both. A pipeline agent has no pins sensor."""
    fake_app.revision = 11
    pins = {"open": 2, "titles": ["Room order", "Boiler use"]}
    fake_app.agents.append(agent(id=CODE, name="Coder", blocked=[], pins=pins))
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: find(hass, CODE) is not None)
    state = current(hass)
    assert state.state == "2"
    assert state.attributes["titles"] == ["Room order", "Boiler use"]
    assert state.attributes[ATTR_STATE_CLASS] == SensorStateClass.MEASUREMENT
    assert find(hass, AGENT) is None

    later = agent(id=CODE, name="Coder", blocked=[], pins={"open": 0, "titles": []})
    await fake_app.push({"type": "agent", "agent": later})
    await wait_for(hass, lambda: current(hass).state == "0")
    assert current(hass).attributes["titles"] == []


async def test_an_older_app_gives_an_unknown_pin_count(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """An app before revision 11 sends no ``pins``: the sensor exists for a
    code agent and shows unknown."""
    fake_app.revision = 10
    fake_app.agents.append(agent(id=CODE, name="Coder", blocked=[]))
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: find(hass, CODE) is not None)
    assert current(hass).state == STATE_UNKNOWN
    assert "titles" not in current(hass).attributes
