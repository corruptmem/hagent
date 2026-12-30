"""Tests of the managed output entities (link revision 2, task-64).

A fake app sends agent snapshots with the field ``outputs``. The tests
check create, update, delete, the restore after an HA restart, the state
while the link is down, and an app of revision 1.
"""

from __future__ import annotations

from typing import Any

import pytest
from custom_components.hagent import const
from custom_components.hagent.const import DOMAIN
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    mock_restore_cache_with_extra_data,
)

from .conftest import FakeApp, agent, make_entry, messages, setup_entry, wait_for

AGENT = "agent-1"


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(const, "BACKOFF_INITIAL", 0.05)
    monkeypatch.setattr(const, "BACKOFF_MAX", 0.1)


def output(**changes: Any) -> dict[str, Any]:
    """The room output of the shared fixture, with changes."""
    value: dict[str, Any] = messages()["hello"]["agents"][0]["outputs"][0]
    value.update(changes)
    return value


ZONE = output(
    key="zone",
    name="Zone",
    device_class="enum",
    options=["home", "away"],
    icon=None,
    value="away",
)
TEMP = output(
    key="temp",
    name="Temperature",
    unit="°C",
    device_class="temperature",
    state_class="measurement",
    icon=None,
    value=21.5,
)
HOME = output(
    key="home",
    name="Someone home",
    platform="binary_sensor",
    device_class="occupancy",
    icon=None,
    value=True,
)


def output_entity(hass: HomeAssistant, platform: str, key: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{AGENT}_output_{key}"
    )


def state_of(hass: HomeAssistant, platform: str, key: str) -> State | None:
    eid = output_entity(hass, platform, key)
    return None if eid is None else hass.states.get(eid)


def value(hass: HomeAssistant, platform: str, key: str) -> str | None:
    current = state_of(hass, platform, key)
    return None if current is None else current.state


async def test_outputs_appear_under_the_agent_device(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.agents = [agent(outputs=[output(), ZONE, TEMP, HOME])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: value(hass, "binary_sensor", "home") == STATE_ON)
    device = dr.async_get(hass).async_get_devices(identifiers={(DOMAIN, AGENT)})[0]
    for platform, key in [
        ("sensor", "room"),
        ("sensor", "zone"),
        ("sensor", "temp"),
        ("binary_sensor", "home"),
    ]:
        eid = output_entity(hass, platform, key)
        assert eid is not None, key
        entry = er.async_get(hass).async_get(eid)
        assert entry is not None
        assert entry.device_id == device.id
    room = state_of(hass, "sensor", "room")
    assert room is not None
    assert room.state == "Hall"
    assert room.attributes["friendly_name"] == "Heating Room"
    assert room.attributes["icon"] == "mdi:map-marker"
    zone = state_of(hass, "sensor", "zone")
    assert zone is not None
    assert zone.state == "away"
    assert zone.attributes["options"] == ["home", "away"]
    assert zone.attributes["device_class"] == "enum"
    temp = state_of(hass, "sensor", "temp")
    assert temp is not None
    assert float(temp.state) == 21.5
    assert temp.attributes["unit_of_measurement"] == "°C"
    assert temp.attributes["state_class"] == "measurement"
    home = state_of(hass, "binary_sensor", "home")
    assert home is not None
    assert home.attributes["device_class"] == "occupancy"


async def test_outputs_update_with_the_app_context_and_go_away(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.agents = [agent(outputs=[output(), HOME])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: value(hass, "sensor", "room") == "Hall")

    changed = output(
        value="Lounge",
        name="Where",
        value_at="2026-01-01T09:00:00+00:00",
        context_id="01JZZZZZZZZZZZZZZZZZZZZZZZ",
    )
    await fake_app.push({"type": "agent", "agent": agent(outputs=[changed, HOME])})
    await wait_for(hass, lambda: value(hass, "sensor", "room") == "Lounge")
    room = state_of(hass, "sensor", "room")
    assert room is not None
    # The state write carries the context ID of the app (own writes).
    assert room.context.id == "01JZZZZZZZZZZZZZZZZZZZZZZZ"
    assert room.attributes["friendly_name"] == "Heating Where"

    # A snapshot without the output removes its entity.
    await fake_app.push({"type": "agent", "agent": agent(outputs=[changed])})
    await wait_for(hass, lambda: output_entity(hass, "binary_sensor", "home") is None)
    assert hass.states.get("binary_sensor.heating_someone_home") is None
    # A new output with the same key comes back.
    await fake_app.push({"type": "agent", "agent": agent(outputs=[changed, HOME])})
    await wait_for(hass, lambda: value(hass, "binary_sensor", "home") == STATE_ON)


async def test_an_empty_output_list_removes_every_output_entity(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """An agent with no outputs left, or a code agent in shadow mode of an
    app before revision 8 (TASK-150): the app sends ``outputs: []``. Each
    output entity of the agent goes."""
    fake_app.agents = [agent(outputs=[output(), HOME])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: value(hass, "binary_sensor", "home") == STATE_ON)
    await fake_app.push({"type": "agent", "agent": agent(outputs=[])})
    await wait_for(hass, lambda: output_entity(hass, "sensor", "room") is None)
    await wait_for(hass, lambda: output_entity(hass, "binary_sensor", "home") is None)
    assert hass.states.get("sensor.heating_room") is None
    assert hass.states.get("binary_sensor.heating_someone_home") is None


async def test_a_mode_switch_of_a_revision_8_app_keeps_the_entities(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """TASK-150: an app of revision 8 sends the outputs of a code agent in
    shadow mode as in live mode. The snapshots after a switch keep the
    registry entry, the entity ID and the user's customisation, and the
    values that the shadow agent sets reach HA."""
    fake_app.revision = 8
    fake_app.agents = [agent(outputs=[output()])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: value(hass, "sensor", "room") == "Hall")
    registry = er.async_get(hass)
    eid = output_entity(hass, "sensor", "room")
    assert eid is not None
    entry = registry.async_get(eid)
    assert entry is not None
    registry.async_update_entity(eid, name="My room")
    # The switch to shadow: the same list, then a new value of the agent.
    await fake_app.push({"type": "agent", "agent": agent(outputs=[output()])})
    shadow = output(value="Attic", value_at="2026-01-01T09:00:00+00:00")
    await fake_app.push({"type": "agent", "agent": agent(outputs=[shadow])})
    await wait_for(hass, lambda: value(hass, "sensor", "room") == "Attic")
    after = registry.async_get(eid)
    assert after is not None
    assert (after.id, after.entity_id, after.name) == (entry.id, eid, "My room")


async def test_a_reconnect_removes_outputs_deleted_meanwhile(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.agents = [agent(outputs=[output(), HOME])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: value(hass, "binary_sensor", "home") == STATE_ON)
    fake_app.agents = [agent(outputs=[output()])]
    await fake_app.drop()
    await wait_for(hass, lambda: output_entity(hass, "binary_sensor", "home") is None)
    assert value(hass, "sensor", "room") == "Hall"


async def test_outputs_are_unavailable_while_the_link_is_down(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.agents = [agent(outputs=[output()])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: value(hass, "sensor", "room") == "Hall")
    port = fake_app.port
    await fake_app.stop()
    await wait_for(hass, lambda: value(hass, "sensor", "room") == STATE_UNAVAILABLE)
    fake_app.port = port
    await fake_app.start()
    await wait_for(hass, lambda: value(hass, "sensor", "room") == "Hall")


async def test_outputs_take_the_app_value_after_an_ha_restart(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """The app database holds the value, so HA needs no restore.

    Review L2: an old HA state of the same entity ID (for example of a
    deleted output) never shows. Before its first value, an output is
    unknown.
    """
    room_id = "sensor.heating_room"
    home_id = "binary_sensor.heating_someone_home"
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(room_id, "Garden"),
                {"native_value": "Garden", "native_unit_of_measurement": None},
            ),
            (State(home_id, STATE_OFF), {}),
        ],
    )
    # The registry entries that HA kept from the run before the restart.
    entry = make_entry(fake_app)
    entry.add_to_hass(hass)
    entities = er.async_get(hass)
    entities.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{AGENT}_output_room",
        suggested_object_id="heating_room",
        config_entry=entry,
    )
    entities.async_get_or_create(
        "binary_sensor",
        DOMAIN,
        f"{AGENT}_output_home",
        suggested_object_id="heating_someone_home",
        config_entry=entry,
    )
    no_value = {"value": None, "value_at": None, "context_id": None}
    fake_app.agents = [agent(outputs=[output(**no_value), {**HOME, **no_value}])]
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await wait_for(hass, lambda: value(hass, "sensor", "room") == STATE_UNKNOWN)
    assert value(hass, "binary_sensor", "home") == STATE_UNKNOWN
    # The app value shows.
    await fake_app.push({"type": "agent", "agent": agent(outputs=[output(), HOME])})
    await wait_for(hass, lambda: value(hass, "sensor", "room") == "Hall")
    assert value(hass, "binary_sensor", "home") == STATE_ON


async def test_a_snapshot_without_outputs_keeps_the_last_values(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """Review M1: an app of revision 2 leaves ``outputs`` out when it cannot
    read them. The entities stay, with their last values."""
    fake_app.agents = [agent(outputs=[output(), HOME])]
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: value(hass, "binary_sensor", "home") == STATE_ON)
    failed = agent(status="running")
    del failed["outputs"]
    await fake_app.push({"type": "agent", "agent": failed})
    await hass.async_block_till_done()
    assert value(hass, "sensor", "room") == "Hall"
    assert value(hass, "binary_sensor", "home") == STATE_ON
    # After a reconnect whose hello has no outputs, the values can be old. The
    # entities stay, and are not available until the app sends the outputs.
    fake_app.agents = [failed]
    await fake_app.drop()
    await wait_for(hass, lambda: fake_app.connects >= 2)
    await wait_for(hass, lambda: not entry.runtime_data.current(AGENT, "outputs"))
    await hass.async_block_till_done()
    assert value(hass, "sensor", "room") == STATE_UNAVAILABLE
    assert value(hass, "binary_sensor", "home") == STATE_UNAVAILABLE
    assert output_entity(hass, "sensor", "room") is not None
    await fake_app.push({"type": "agent", "agent": agent(outputs=[output(), HOME])})
    await wait_for(hass, lambda: value(hass, "sensor", "room") == "Hall")
    assert value(hass, "binary_sensor", "home") == STATE_ON


async def test_withheld_outputs_show_unavailable_and_a_status_attribute(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """Review R2: when the app leaves out the outputs for their size, the
    entities stay, but show unavailable. The status sensor says why."""
    fake_app.agents = [agent(outputs=[output(), HOME])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: value(hass, "binary_sensor", "home") == STATE_ON)
    status = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{AGENT}_status")
    assert status is not None
    assert "outputs_withheld" not in hass.states.get(status).attributes
    withheld = agent(outputs_withheld=True)
    del withheld["outputs"]
    await fake_app.push({"type": "agent", "agent": withheld})
    await wait_for(hass, lambda: value(hass, "sensor", "room") == STATE_UNAVAILABLE)
    assert value(hass, "binary_sensor", "home") == STATE_UNAVAILABLE
    assert hass.states.get(status).attributes["outputs_withheld"] is True
    assert output_entity(hass, "sensor", "room") is not None
    # When the outputs fit again, the entities show the values again.
    await fake_app.push({"type": "agent", "agent": agent(outputs=[output(), HOME])})
    await wait_for(hass, lambda: value(hass, "sensor", "room") == "Hall")
    assert "outputs_withheld" not in hass.states.get(status).attributes


async def test_an_app_of_revision_1_keeps_the_output_entities(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """A snapshot without ``outputs`` adds and removes no output entity."""
    fake_app.agents = [agent(outputs=[output()])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: value(hass, "sensor", "room") == "Hall")
    old = agent()
    del old["outputs"]
    fake_app.agents = [old]
    fake_app.revision = 1
    await fake_app.drop()
    await wait_for(hass, lambda: fake_app.connects >= 2)
    await hass.async_block_till_done()
    assert output_entity(hass, "sensor", "room") is not None
    await fake_app.push({"type": "agent", "agent": old})
    await hass.async_block_till_done()
    assert output_entity(hass, "sensor", "room") is not None


async def test_output_attributes_show_as_state_attributes(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """TASK-152 (link revision 9): the attributes of an output value are
    extra state attributes of the entity. A write without attributes clears
    them, with the context of the app."""
    fake_app.revision = 9
    first = output(
        attributes={
            "source": "survey",
            "confidence": 0.8,
            "ok": True,
            "rooms": ["hall", {"name": "kitchen", "people": [1, None]}],
            "model": {"weights": {"a": 0.5}, "tags": []},
        }
    )
    fake_app.agents = [agent(outputs=[first])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: value(hass, "sensor", "room") == "Hall")
    room = state_of(hass, "sensor", "room")
    assert room is not None
    assert room.attributes["source"] == "survey"
    assert room.attributes["confidence"] == 0.8
    assert room.attributes["ok"] is True
    # TASK-253 (link revision 17): lists and objects at any depth.
    assert room.attributes["rooms"] == [
        "hall",
        {"name": "kitchen", "people": [1, None]},
    ]
    assert room.attributes["model"] == {"weights": {"a": 0.5}, "tags": []}

    # The same value with no attributes: the app sends a new value_at.
    cleared = output(
        attributes={},
        value_at="2026-01-01T09:00:00+00:00",
        context_id="01JZZZZZZZZZZZZZZZZZZZZZZY",
    )
    await fake_app.push({"type": "agent", "agent": agent(outputs=[cleared])})

    def cleared_in_ha() -> bool:
        current = state_of(hass, "sensor", "room")
        return current is not None and "source" not in current.attributes

    await wait_for(hass, cleared_in_ha)
    room = state_of(hass, "sensor", "room")
    assert room is not None
    assert room.context.id == "01JZZZZZZZZZZZZZZZZZZZZZZY"
    assert room.state == "Hall"


async def test_output_attributes_cannot_replace_the_attributes_of_ha(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """TASK-152: the app refuses the names that HA sets itself. A forged
    snapshot with such names changes no attribute of HA. Since TASK-253 the
    entity keeps lists, objects and each count of names, and drops only a
    value that HA cannot encode."""
    fake_app.revision = 9
    forged = {
        "options": ["x"],
        "state_class": "total",
        "unit_of_measurement": "K",
        "device_class": "power",
        "friendly_name": "Forged",
        "icon": "mdi:alert",
        "nested": {"a": 1},
        "listed": [1, 2],
        "huge": 2**64,
        **{f"a{i:02d}": i for i in range(20)},
    }
    fake_app.agents = [agent(outputs=[ZONE | {"attributes": forged}, TEMP])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: value(hass, "sensor", "zone") == "away")
    zone = state_of(hass, "sensor", "zone")
    assert zone is not None
    assert zone.attributes["options"] == ["home", "away"]
    assert zone.attributes["device_class"] == "enum"
    assert zone.attributes["friendly_name"] == "Heating Zone"
    assert "state_class" not in zone.attributes
    assert "unit_of_measurement" not in zone.attributes
    assert "icon" not in zone.attributes
    assert zone.attributes["nested"] == {"a": 1}
    assert zone.attributes["listed"] == [1, 2]
    assert "huge" not in zone.attributes
    extra = [k for k in zone.attributes if k.startswith("a") and k[1:].isdigit()]
    assert extra == [f"a{i:02d}" for i in range(20)]


async def test_an_app_before_revision_9_sends_no_attributes(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """An app before revision 9 sends outputs with no field ``attributes``:
    the entity then has no extra attributes."""
    fake_app.revision = 8
    old = output()
    old.pop("attributes", None)
    fake_app.agents = [agent(outputs=[old])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: value(hass, "sensor", "room") == "Hall")
    room = state_of(hass, "sensor", "room")
    assert room is not None
    assert set(room.attributes) == {"friendly_name", "icon"}
