"""Tests of the first state writes after the link connects again.

The app can change while the link is down. An entity must go from
``unavailable`` to the value that the app has now. The tests record the
``state_changed`` events, because a state trigger of HA acts on each of them.
"""

from __future__ import annotations

from typing import Any

import pytest
from custom_components.hagent import const
from custom_components.hagent.const import DOMAIN
from homeassistant.const import EVENT_STATE_CHANGED, STATE_OFF, STATE_UNAVAILABLE
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er

from .conftest import FakeApp, agent, messages, setup_entry, wait_for

AGENT = "agent-1"
OTHER = "agent-2"
CONTEXT = "01JABCDEFGHJKMNPQRSTVWXYZ9"


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(const, "BACKOFF_INITIAL", 0.05)
    monkeypatch.setattr(const, "BACKOFF_MAX", 0.1)


def output(key: str, platform: str, value: Any, **changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = messages()["hello"]["agents"][0]["outputs"][0]
    named = {"key": key, "name": key.title(), "platform": platform, "icon": None}
    return found | named | {"value": value} | changes


def device(name: str) -> dict[str, Any]:
    return {"key": "probe", "name": name, "model": None, "suggested_area": None}


def entity_id(hass: HomeAssistant, platform: str, part: str) -> str:
    found = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{AGENT}_{part}")
    assert found is not None, part
    return found


async def test_no_entity_writes_a_state_from_before_the_drop(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.revision = const.PROTOCOL_REVISION
    before = [
        output("window", "binary_sensor", True),
        output("room", "sensor", "Hall", device="probe"),
        output("same", "sensor", "still"),
        output("gone", "sensor", "old"),
    ]
    fake_app.agents = [
        agent(outputs=before, devices=[device("Probe")]),
        agent(id=OTHER, name="Lights", outputs=[output("gone", "sensor", "old")]),
    ]
    entry = await setup_entry(hass, fake_app)
    await wait_for(
        hass,
        lambda: (
            er.async_get(hass).async_get_entity_id(
                "sensor", DOMAIN, f"{OTHER}_output_gone"
            )
            is not None
        ),
    )
    await hass.async_block_till_done()
    link = er.async_get(hass).async_get_entity_id(
        "binary_sensor", DOMAIN, f"{entry.entry_id}_link"
    )
    ids = {
        e.entity_id
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    } - {link}
    window = entity_id(hass, "binary_sensor", "output_window")
    room = entity_id(hass, "sensor", "output_room")
    same = entity_id(hass, "sensor", "output_same")
    status = entity_id(hass, "sensor", "status")
    cost = entity_id(hass, "sensor", "cost_today")
    enabled = entity_id(hass, "switch", "enabled")
    seen: dict[str, list[State | None]] = {i: [] for i in ids}

    @callback
    def record(event: Event[Any]) -> None:
        if event.data["entity_id"] in seen:
            seen[event.data["entity_id"]].append(event.data["new_state"])

    hass.bus.async_listen(EVENT_STATE_CHANGED, record)
    # A new name and version change the devices, and an agent, an output and
    # Assist go: each of them can write an entity.
    fake_app.agents = [
        agent(
            name="Heat",
            version=9,
            assist=False,
            enabled=False,
            status="off",
            cost_today_usd=0.75,
            outputs=[
                output("window", "binary_sensor", False),
                output("room", "sensor", "Attic", device="probe"),
                output("same", "sensor", "still"),
            ],
            devices=[device("Sensor")],
        )
    ]
    await fake_app.drop()
    await wait_for(hass, lambda: fake_app.connects == 2)
    await wait_for(hass, lambda: hass.states.is_state(window, STATE_OFF))
    await hass.async_block_till_done()

    def values(entity: str) -> list[str]:
        return [s.state for s in seen[entity] if s is not None]

    def once(entity: str) -> list[str]:
        """The states without repeats: a new name also gives an event."""
        found = values(entity)
        return [s for n, s in enumerate(found) if n == 0 or found[n - 1] != s]

    assert once(window) == [STATE_UNAVAILABLE, STATE_OFF]
    assert once(room) == [STATE_UNAVAILABLE, "Attic"]
    assert once(same) == [STATE_UNAVAILABLE, "still"]
    assert once(status) == [STATE_UNAVAILABLE, "off"]
    assert once(cost) == [STATE_UNAVAILABLE, "0.75"]
    assert once(enabled) == [STATE_UNAVAILABLE, STATE_OFF]
    # The entities that went show no state again.
    left = {window, room, same, status, cost, enabled}
    current = {
        e.entity_id
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    }
    gone = ids - current
    assert len(gone) >= 3
    assert not gone & left
    for entity in gone:
        assert set(values(entity)) == {STATE_UNAVAILABLE}, entity


async def test_the_link_sensor_turns_on_after_the_entities(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.agents = [agent(outputs=[output("room", "sensor", "Hall")])]
    entry = await setup_entry(hass, fake_app)
    link = er.async_get(hass).async_get_entity_id(
        "binary_sensor", DOMAIN, f"{entry.entry_id}_link"
    )
    assert link is not None
    await wait_for(hass, lambda: hass.states.is_state(link, "on"))
    room = entity_id(hass, "sensor", "output_room")
    shown: list[str] = []

    @callback
    def record(event: Event[Any]) -> None:
        new = event.data["new_state"]
        if event.data["entity_id"] == link and new is not None and new.state == "on":
            state = hass.states.get(room)
            shown.append("" if state is None else state.state)

    hass.bus.async_listen(EVENT_STATE_CHANGED, record)
    later = {"value_at": "2026-01-01T09:00:00+00:00", "context_id": CONTEXT}
    fake_app.agents = [agent(outputs=[output("room", "sensor", "Attic", **later)])]
    await fake_app.drop()
    await wait_for(hass, lambda: bool(shown))
    assert shown == ["Attic"]
    # The write of the new value has the context that the app gave it.
    state = hass.states.get(room)
    assert state is not None
    assert state.context.id == CONTEXT
