"""Tests of the managed devices against HA Core 2026.11.1 (TASK-137).

No released pytest-homeassistant-custom-component supports HA Core 2026.11
yet. These tests start a bare HA instance with the real registries and
drive ``HagentRuntime`` with agent snapshots, in place of the link. The
tests in tests/ cover the link and the HA set-up.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from custom_components.hagent.const import DOMAIN
from custom_components.hagent.runtime import HagentRuntime
from custom_components.hagent.sensor import HagentOutputSensor
from homeassistant.config_entries import ConfigEntries, ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import category_registry as cr
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import label_registry as lr

AGENT = "0123456789abcdef0123456789abcdef"


@pytest.fixture
async def hass(tmp_path: Path) -> AsyncIterator[HomeAssistant]:
    instance = HomeAssistant(str(tmp_path))
    instance.config_entries = ConfigEntries(instance, {})
    instance.config_entries._initialized.set()  # a bare test instance
    dr.async_setup(instance)
    for registry in (ar, cr, dr, er, fr, ir, lr):
        await registry.async_load(instance)
    yield instance
    await instance.async_stop(force=True)


@pytest.fixture
def runtime(hass: HomeAssistant) -> HagentRuntime:
    entry = ConfigEntry(
        domain=DOMAIN,
        title="hagent",
        data={},
        options={},
        source="user",
        version=1,
        minor_version=1,
        unique_id="installation-1",
        discovery_keys={},  # type: ignore[arg-type]
        subentries_data=None,
        state=ConfigEntryState.LOADED,
    )
    hass.config_entries._entries[entry.entry_id] = entry
    return HagentRuntime(hass, entry)


def output(key: str, device: str | None = None) -> dict[str, Any]:
    return {
        "key": key,
        "name": key.title(),
        "platform": "sensor",
        "unit": None,
        "device_class": None,
        "state_class": None,
        "options": None,
        "icon": None,
        "device": device,
        "value": None,
        "value_at": None,
        "context_id": None,
    }


def snapshot(
    devices: list[dict[str, Any]] | None, outputs: list[dict[str, Any]]
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "id": AGENT,
        "name": "Climate",
        "version": 1,
        "outputs": outputs,
    }
    if devices is not None:
        value["devices"] = devices
    return value


BED = {
    "key": "bed",
    "name": "Bed",
    "suggested_area": "Bedroom",
    "model": "Room readings",
}
HALL = {"key": "hall", "name": "Hall", "suggested_area": None, "model": None}


def device_of(runtime: HagentRuntime, key: str | None) -> dr.DeviceEntry | None:
    ident = AGENT if key is None else f"{AGENT}_device_{key}"
    return dr.async_get(runtime.hass).async_get_device_by_identifier(
        (DOMAIN, ident), runtime.entry.entry_id
    )


def add_entity(runtime: HagentRuntime, key: str, device_id: str) -> str:
    """Register an output entity, as the sensor platform does."""
    entry = er.async_get(runtime.hass).async_get_or_create(
        "sensor",
        DOMAIN,
        f"{AGENT}_output_{key}",
        config_entry=runtime.entry,
        device_id=device_id,
    )
    return entry.entity_id


def device_id_of(runtime: HagentRuntime, entity_id: str) -> str | None:
    entry = er.async_get(runtime.hass).async_get(entity_id)
    return None if entry is None else entry.device_id


async def test_devices_are_made_moved_and_removed(runtime: HagentRuntime) -> None:
    bedroom = ar.async_get(runtime.hass).async_create("Bedroom")
    runtime.on_hello(
        {"revision": 6, "agents": [snapshot([BED, HALL], [output("t", "bed")])]}
    )
    bed, hall, parent = (device_of(runtime, k) for k in ("bed", "hall", None))
    assert bed is not None and hall is not None and parent is not None
    assert bed.via_device_id == parent.id
    assert (bed.name, bed.model, bed.manufacturer) == ("Bed", "Room readings", "hagent")
    assert bed.area_id == bedroom.id
    assert hall.area_id is None

    # The platform adds the entity on the device of the output.
    sensor = HagentOutputSensor(runtime, AGENT, "t")
    info = sensor.device_info
    assert info is not None
    assert info["identifiers"] == {(DOMAIN, f"{AGENT}_device_bed")}
    entity_id = add_entity(runtime, "t", bed.id)

    # The output moves to the hall, and the bed device goes after the move.
    runtime.on_message(
        {"type": "agent", "agent": snapshot([HALL], [output("t", "hall")])}
    )
    assert device_of(runtime, "bed") is None
    assert device_id_of(runtime, entity_id) == hall.id

    # An app before revision 6: no devices, so the output goes back.
    runtime.on_message({"type": "agent", "agent": snapshot(None, [output("t")])})
    assert device_of(runtime, "hall") is None
    assert device_id_of(runtime, entity_id) == parent.id


async def test_a_snapshot_without_outputs_keeps_the_devices(
    runtime: HagentRuntime,
) -> None:
    runtime.on_hello({"revision": 6, "agents": [snapshot([BED], [output("t", "bed")])]})
    withheld = snapshot(None, [])
    del withheld["outputs"]
    withheld["outputs_withheld"] = True
    runtime.on_message({"type": "agent", "agent": withheld})
    assert device_of(runtime, "bed") is not None
    assert runtime.agents[AGENT]["devices"] == [BED]


async def test_a_gone_agent_takes_its_devices(runtime: HagentRuntime) -> None:
    runtime.on_hello({"revision": 6, "agents": [snapshot([BED], [])]})
    bed = device_of(runtime, "bed")
    assert bed is not None
    assert runtime.agent_for_device(bed.id) == AGENT
    runtime.on_hello({"revision": 6, "agents": []})
    assert device_of(runtime, "bed") is None
    assert device_of(runtime, None) is None


FUSION = {
    "key": "fusion",
    "name": "Utility Room Climate Fusion",
    "suggested_area": "Utility Room",
    "model": None,
}


def old_entity(runtime: HagentRuntime, key: str, name: str, device_id: str) -> str:
    """Register an output entity as an older integration did: HA makes the
    entity ID from the area, the device name and the raw output name."""
    entry = er.async_get(runtime.hass).async_get_or_create(
        "sensor",
        DOMAIN,
        f"{AGENT}_output_{key}",
        config_entry=runtime.entry,
        device_id=device_id,
        has_entity_name=True,
        object_id_base=name,
        original_name=name,
    )
    return entry.entity_id


async def test_old_entity_ids_are_renamed_once(runtime: HagentRuntime) -> None:
    """TASK-154 against HA Core 2026.11: HA makes the old ID, the runtime
    renames it once, and an ID that the user set stays."""
    ar.async_get(runtime.hass).async_create("Utility Room")
    devices = dr.async_get(runtime.hass)
    # The device of an older integration, with the raw name.
    parent = devices.async_get_or_create(
        config_entry_id=runtime.entry.entry_id,
        identifiers={(DOMAIN, AGENT)},
        name="Climate",
    )
    area = ar.async_get(runtime.hass).async_get_area_by_name("Utility Room")
    assert area is not None
    fusion = devices.async_get_or_create(
        config_entry_id=runtime.entry.entry_id,
        identifiers={(DOMAIN, f"{AGENT}_device_fusion")},
        name="Utility Room Climate Fusion",
        via_device_id=parent.id,
    )
    devices.async_update_device(fusion.id, area_id=area.id)
    ah = old_entity(runtime, "ah", "Utility Room Absolute Humidity", fusion.id)
    assert ah == (
        "sensor.utility_room_utility_room_climate_fusion_utility_room_absolute_humidity"
    )
    dew = old_entity(runtime, "dew", "Utility Room Dew Point", fusion.id)
    entities = er.async_get(runtime.hass)
    entities.async_update_entity(dew, new_entity_id="sensor.my_dew_point")

    ah_spec = {**output("ah", "fusion"), "name": "Utility Room Absolute Humidity"}
    dew_spec = {**output("dew", "fusion"), "name": "Utility Room Dew Point"}
    runtime.on_hello(
        {"revision": 6, "agents": [snapshot([FUSION], [ah_spec, dew_spec])]}
    )
    found = device_of(runtime, "fusion")
    assert found is not None and found.name == "Climate Fusion"
    new = "sensor.utility_room_climate_fusion_absolute_humidity"
    assert entities.async_get_entity_id("sensor", DOMAIN, f"{AGENT}_output_ah") == new
    assert entities.async_get_entity_id("sensor", DOMAIN, f"{AGENT}_output_dew") == (
        "sensor.my_dew_point"
    )
    sensor = HagentOutputSensor(runtime, AGENT, "ah")
    assert sensor.name == "Absolute Humidity"
    info = sensor.device_info
    assert info is not None and info["name"] == "Climate Fusion"

    # Once only: the user sets the old ID again, and it stays.
    entities.async_update_entity(new, new_entity_id=ah)
    runtime.on_hello(
        {"revision": 6, "agents": [snapshot([FUSION], [ah_spec, dew_spec])]}
    )
    assert entities.async_get_entity_id("sensor", DOMAIN, f"{AGENT}_output_ah") == ah
