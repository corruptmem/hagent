"""Tests of the managed devices (link revision 6, TASK-137).

A fake app sends agent snapshots with the fields ``devices`` and
``outputs``. The tests check the device below the agent device, the
suggested area, the move of an output between devices, the removal of a
dropped device, a reconnect and an app before revision 6.
"""

from __future__ import annotations

from typing import Any

import pytest
from custom_components.hagent import const
from custom_components.hagent.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .conftest import FakeApp, agent, messages, setup_entry, wait_for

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


def device(key: str, name: str, **changes: Any) -> dict[str, Any]:
    return {"key": key, "name": name, "suggested_area": None, "model": None, **changes}


BED = device("bed", "Bedroom Climate", suggested_area="Bedroom", model="Room readings")
HALL = device("hall", "Hall Climate")


def device_of(hass: HomeAssistant, key: str | None) -> dr.DeviceEntry | None:
    ident = AGENT if key is None else f"{AGENT}_device_{key}"
    found = dr.async_get(hass).async_get_devices(identifiers={(DOMAIN, ident)})
    return found[0] if found else None


def entity_device(hass: HomeAssistant, key: str) -> str | None:
    entities = er.async_get(hass)
    eid = entities.async_get_entity_id("sensor", DOMAIN, f"{AGENT}_output_{key}")
    entry = None if eid is None else entities.async_get(eid)
    return None if entry is None else entry.device_id


def friendly_name(hass: HomeAssistant, key: str) -> str | None:
    eid = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{AGENT}_output_{key}"
    )
    state = None if eid is None else hass.states.get(eid)
    return None if state is None else state.attributes.get("friendly_name")


async def test_outputs_go_on_their_device_below_the_agent_device(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    bedroom = ar.async_get(hass).async_create("Bedroom")
    fake_app.agents = [
        agent(
            devices=[BED],
            outputs=[output(device="bed"), output(key="flow", name="Flow")],
        )
    ]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: entity_device(hass, "flow") is not None)
    await wait_for(hass, lambda: entity_device(hass, "room") is not None)
    bed, parent = device_of(hass, "bed"), device_of(hass, None)
    assert bed is not None and parent is not None
    # The area name leaves the device name (TASK-154).
    assert (bed.name, bed.model, bed.manufacturer) == (
        "Climate",
        "Room readings",
        "hagent",
    )
    assert bed.via_device_id == parent.id
    # The area name matches an HA area.
    assert bed.area_id == bedroom.id
    assert entity_device(hass, "room") == bed.id
    assert entity_device(hass, "flow") == parent.id
    # has_entity_name: HA shows the device name and the output name.
    assert friendly_name(hass, "room") == "Climate Room"


async def test_the_suggested_area_is_an_id_or_a_name_and_never_a_new_area(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    areas = ar.async_get(hass)
    hall = areas.async_create("Hall")
    fake_app.agents = [
        agent(
            devices=[
                device("a", "A", suggested_area=hall.id),
                device("b", "B", suggested_area="Nowhere"),
            ],
            outputs=[],
        )
    ]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: device_of(hass, "b") is not None)
    a, b = device_of(hass, "a"), device_of(hass, "b")
    assert a is not None and b is not None
    assert a.area_id == hall.id
    assert b.area_id is None
    assert areas.async_get_area_by_name("Nowhere") is None

    # The area applies at the create only: a later change in HA wins.
    kitchen = areas.async_create("Kitchen")
    dr.async_get(hass).async_update_device(a.id, area_id=kitchen.id)
    await fake_app.push(
        {
            "type": "agent",
            "agent": agent(
                devices=[device("a", "A2", suggested_area="Hall")], outputs=[]
            ),
        }
    )
    await wait_for(
        hass, lambda: (d := device_of(hass, "a")) is not None and d.name == "A2"
    )
    found = device_of(hass, "a")
    assert found is not None and found.area_id == kitchen.id


async def test_an_output_moves_and_a_dropped_device_goes(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.agents = [agent(devices=[BED, HALL], outputs=[output(device="bed")])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: entity_device(hass, "room") is not None)
    bed = device_of(hass, "bed")
    assert bed is not None and entity_device(hass, "room") == bed.id

    # The output moves to the hall device, and the bed device goes. The
    # entity stays: the move comes first.
    await fake_app.push(
        {
            "type": "agent",
            "agent": agent(devices=[HALL], outputs=[output(device="hall")]),
        }
    )
    await wait_for(hass, lambda: device_of(hass, "bed") is None)
    hall = device_of(hass, "hall")
    assert hall is not None and entity_device(hass, "room") == hall.id
    await wait_for(hass, lambda: friendly_name(hass, "room") == "Hall Climate Room")

    # Back to the agent device, and the hall device goes too.
    await fake_app.push(
        {"type": "agent", "agent": agent(devices=[], outputs=[output()])}
    )
    await wait_for(hass, lambda: device_of(hass, "hall") is None)
    parent = device_of(hass, None)
    assert parent is not None and entity_device(hass, "room") == parent.id


def target(**changes: Any) -> dict[str, Any]:
    """A number input (TASK-271)."""
    return {
        "key": "target",
        "name": "Bedroom Climate Target",
        "platform": "number",
        "min": 5.0,
        "max": 25.0,
        "step": 0.5,
        "value": 20,
        "value_at": None,
        "device": None,
        **changes,
    }


def input_entry(hass: HomeAssistant) -> er.RegistryEntry | None:
    entities = er.async_get(hass)
    eid = entities.async_get_entity_id("number", DOMAIN, f"{AGENT}_input_target")
    return None if eid is None else entities.async_get(eid)


def input_device(hass: HomeAssistant) -> str | None:
    entry = input_entry(hass)
    return None if entry is None else entry.device_id


async def test_an_input_goes_on_its_device_moves_and_keeps_its_entity_id(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """TASK-271: a managed device can have inputs only. A move comes before
    the removal of a device, so the entity and its ID stay."""
    ar.async_get(hass).async_create("Bedroom")
    fake_app.agents = [
        agent(devices=[BED, HALL], outputs=[], inputs=[target(device="bed")])
    ]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: input_entry(hass) is not None)
    first, bed = input_entry(hass), device_of(hass, "bed")
    assert first is not None and bed is not None
    assert first.device_id == bed.id
    # The names of the area and the device do not come two times.
    state = hass.states.get(first.entity_id)
    assert state is not None
    assert state.attributes["friendly_name"] == "Climate Target"

    async def push(devices: list[Any], **changes: Any) -> None:
        snapshot = agent(devices=devices, outputs=[], inputs=[target(**changes)])
        await fake_app.push({"type": "agent", "agent": snapshot})

    await push([HALL], device="hall")
    await wait_for(hass, lambda: device_of(hass, "bed") is None)
    hall = device_of(hass, "hall")
    assert hall is not None and input_device(hass) == hall.id
    await push([])
    await wait_for(hass, lambda: device_of(hass, "hall") is None)
    parent, last = device_of(hass, None), input_entry(hass)
    assert parent is not None and last is not None
    assert (last.device_id, last.entity_id) == (parent.id, first.entity_id)


async def test_an_input_keeps_its_entity_id_across_a_restart(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """TASK-271: HA loads the integration again, and the app sends a hello."""
    fake_app.agents = [agent(devices=[BED], outputs=[], inputs=[target(device="bed")])]
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: input_entry(hass) is not None)
    first = input_entry(hass)
    assert first is not None
    renamed = er.async_get(hass).async_update_entity(
        first.entity_id, new_entity_id="number.my_target"
    )
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await hass.config_entries.async_setup(entry.entry_id)

    def shown() -> bool:
        state = hass.states.get("number.my_target")
        return state is not None and state.state == "20.0"

    await wait_for(hass, shown)
    last = input_entry(hass)
    assert last is not None
    assert (last.id, last.device_id) == (renamed.id, first.device_id)


async def test_an_app_before_revision_20_keeps_inputs_on_the_agent_device(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    old = target()
    del old["device"]
    fake_app.revision = 19
    fake_app.agents = [agent(devices=[BED], outputs=[], inputs=[old])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: input_entry(hass) is not None)
    parent = device_of(hass, None)
    assert parent is not None and input_device(hass) == parent.id


async def test_a_renamed_entity_stays_on_its_new_device(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """Review S1: HA adds the same entity object again after an entity ID
    change. Its device must follow the snapshot, not the first device."""
    fake_app.agents = [agent(devices=[BED, HALL], outputs=[output(device="bed")])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: entity_device(hass, "room") is not None)
    await fake_app.push(
        {
            "type": "agent",
            "agent": agent(devices=[HALL], outputs=[output(device="hall")]),
        }
    )
    await wait_for(hass, lambda: device_of(hass, "bed") is None)
    entities = er.async_get(hass)
    eid = entities.async_get_entity_id("sensor", DOMAIN, f"{AGENT}_output_room")
    assert eid is not None
    entities.async_update_entity(eid, new_entity_id="sensor.renamed_room")
    await hass.async_block_till_done()
    hall = device_of(hass, "hall")
    assert hall is not None and entity_device(hass, "room") == hall.id
    assert device_of(hass, "bed") is None


async def test_a_snapshot_without_outputs_changes_no_device(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.revision = 6
    fake_app.agents = [agent(devices=[BED], outputs=[output(device="bed")])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: entity_device(hass, "room") is not None)
    withheld = agent(outputs_withheld=True)
    del withheld["outputs"]
    del withheld["devices"]
    await fake_app.push({"type": "agent", "agent": withheld})
    await hass.async_block_till_done()
    bed = device_of(hass, "bed")
    assert bed is not None and entity_device(hass, "room") == bed.id


async def test_a_reconnect_removes_devices_of_gone_agents_and_keeps_the_rest(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    other = agent(id="agent-2", name="Other", devices=[HALL], outputs=[])
    fake_app.agents = [agent(devices=[BED], outputs=[output(device="bed")]), other]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: entity_device(hass, "room") is not None)
    devices = dr.async_get(hass)
    hall = {(DOMAIN, "agent-2_device_hall")}
    assert devices.async_get_devices(identifiers=hall)
    fake_app.agents = [agent(devices=[BED], outputs=[output(device="bed")])]
    await fake_app.drop()
    await wait_for(
        hass,
        lambda: not devices.async_get_devices(identifiers=hall),
    )
    bed = device_of(hass, "bed")
    assert bed is not None and entity_device(hass, "room") == bed.id


async def test_an_app_before_revision_6_keeps_outputs_on_the_agent_device(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """An older app sends no ``devices``: the output field ``device`` of a
    newer spec means nothing, and no managed device stays."""
    fake_app.agents = [agent(devices=[BED], outputs=[output(device="bed")])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: entity_device(hass, "room") is not None)
    old = agent(outputs=[output(device="bed")])
    del old["devices"]
    fake_app.agents = [old]
    await fake_app.drop()
    await wait_for(hass, lambda: device_of(hass, "bed") is None)
    parent = device_of(hass, None)
    assert parent is not None and entity_device(hass, "room") == parent.id


async def test_a_removed_agent_takes_its_devices(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.agents = [agent(devices=[BED], outputs=[output(device="bed")])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: entity_device(hass, "room") is not None)
    await fake_app.push({"type": "agent_removed", "agent_id": AGENT})
    await wait_for(hass, lambda: device_of(hass, "bed") is None)
    assert device_of(hass, None) is None


async def test_a_device_trigger_on_a_managed_device_names_its_agent(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    entry = None
    fake_app.agents = [agent(devices=[BED], outputs=[])]
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: device_of(hass, "bed") is not None)
    bed = device_of(hass, "bed")
    assert bed is not None
    assert entry.runtime_data.agent_for_device(bed.id) == AGENT
