"""Tests of the clean device and entity names (TASK-154).

HA builds the ID of a new entity from the area, the device name and the
entity name. The tests check the name cleaning, the clean IDs of new
entities, and the one-time rename of the entities that HA made from the
old names. The old IDs come from HA itself: the first set-up runs with the
cleaning turned off.
"""

from __future__ import annotations

from typing import Any

import pytest
from custom_components.hagent import const, runtime
from custom_components.hagent.const import DOMAIN
from custom_components.hagent.runtime import NAMES_CLEANED, clean_name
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


def output(key: str, name: str, device: str | None) -> dict[str, Any]:
    value: dict[str, Any] = messages()["hello"]["agents"][0]["outputs"][0]
    value.update(key=key, name=name, device=device)
    return value


FUSION = {
    "key": "fusion",
    "name": "Utility Room Climate Fusion",
    "suggested_area": "Utility Room",
    "model": None,
}
HEATING = {
    "key": "heating",
    "name": "Bedroom Heating",
    "suggested_area": "Bedroom",
    "model": None,
}
OUTPUTS = [
    output("ah", "Utility Room Absolute Humidity", "fusion"),
    output("mrt", "Bedroom estimated MRT", "heating"),
    output("target", "Bedroom target", "heating"),
]

OLD_AH = (
    "sensor.utility_room_utility_room_climate_fusion_utility_room_absolute_humidity"
)
OLD_MRT = "sensor.bedroom_bedroom_heating_bedroom_estimated_mrt"
NEW_AH = "sensor.utility_room_climate_fusion_absolute_humidity"
NEW_MRT = "sensor.bedroom_heating_estimated_mrt"


def entity_id(hass: HomeAssistant, key: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{AGENT}_output_{key}"
    )


def device_name(hass: HomeAssistant, key: str) -> str | None:
    found = dr.async_get(hass).async_get_devices(
        identifiers={(DOMAIN, f"{AGENT}_device_{key}")}
    )
    return found[0].name if found else None


def make_areas(hass: HomeAssistant) -> None:
    areas = ar.async_get(hass)
    areas.async_create("Utility Room")
    areas.async_create("Bedroom")


@pytest.mark.parametrize(
    ("name", "prefixes", "expected"),
    [
        ("Utility Room Climate Fusion", ["Utility Room"], "Climate Fusion"),
        ("utility room absolute humidity", ["Utility Room"], "absolute humidity"),
        (
            "Utility Room Climate Fusion Humidity",
            ["Utility Room", "Utility Room Climate Fusion", "Climate Fusion"],
            "Humidity",
        ),
        # Area, then device: the removal repeats.
        ("Bedroom Heating - Bedroom MRT", ["Bedroom", "Heating"], "MRT"),
        # Whole words only.
        ("Bedrooms count", ["Bedroom"], "Bedrooms count"),
        ("Bedroom's lamp", ["Bedroom"], "Bedroom's lamp"),
        ("Bedroom(2) lamp", ["Bedroom"], "Bedroom(2) lamp"),
        # Never empty.
        ("Bedroom", ["Bedroom"], "Bedroom"),
        ("Bedroom -", ["Bedroom"], "Bedroom -"),
        ("Floor", [None, ""], "Floor"),
    ],
)
def test_clean_name(name: str, prefixes: list[str | None], expected: str) -> None:
    assert clean_name(name, prefixes) == expected


async def test_new_entities_get_clean_names_and_ids(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    make_areas(hass)
    fake_app.agents = [agent(devices=[FUSION, HEATING], outputs=OUTPUTS)]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: entity_id(hass, "target") is not None)
    assert device_name(hass, "fusion") == "Climate Fusion"
    assert device_name(hass, "heating") == "Heating"
    assert entity_id(hass, "ah") == NEW_AH
    assert entity_id(hass, "mrt") == NEW_MRT
    state = hass.states.get(NEW_AH)
    assert state is not None
    assert state.attributes["friendly_name"] == "Climate Fusion Absolute Humidity"


async def test_a_device_without_an_ha_area_keeps_the_room(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """HA puts no room in the ID of a device without an area, so the name
    keeps it."""
    fake_app.agents = [agent(devices=[FUSION], outputs=OUTPUTS[:1])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: entity_id(hass, "ah") is not None)
    assert device_name(hass, "fusion") == "Utility Room Climate Fusion"
    assert entity_id(hass, "ah") == NEW_AH


async def test_old_ids_are_renamed_once_and_user_ids_stay(
    hass: HomeAssistant, fake_app: FakeApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_areas(hass)
    # The entities of an older integration: no cleaning.
    with monkeypatch.context() as old:
        old.setattr(runtime, "clean_name", lambda name, _prefixes: name.strip())
        old.setattr(runtime.HagentRuntime, "_clean_output_ids", lambda *_: None)
        fake_app.agents = [agent(devices=[FUSION, HEATING], outputs=OUTPUTS)]
        await setup_entry(hass, fake_app)
        await wait_for(hass, lambda: entity_id(hass, "target") is not None)
        # HA itself made these IDs from the old names.
        assert entity_id(hass, "ah") == OLD_AH
        assert entity_id(hass, "mrt") == OLD_MRT
        # The user renames one entity.
        entities = er.async_get(hass)
        target = entity_id(hass, "target")
        assert target == "sensor.bedroom_bedroom_heating_bedroom_target"
        entities.async_update_entity(target, new_entity_id="sensor.my_target")
        await hass.async_block_till_done()

    # The new integration renames the old IDs at the next snapshot.
    await fake_app.drop()
    await wait_for(hass, lambda: entity_id(hass, "ah") == NEW_AH)
    assert entity_id(hass, "mrt") == NEW_MRT
    assert entity_id(hass, "target") == "sensor.my_target"
    assert device_name(hass, "fusion") == "Climate Fusion"
    assert hass.states.get(OLD_AH) is None
    await wait_for(hass, lambda: hass.states.get(NEW_AH) is not None)
    for key in ("ah", "mrt", "target"):
        found = entity_id(hass, key)
        assert found is not None
        entry = entities.async_get(found)
        assert entry is not None
        assert entry.options[DOMAIN][NAMES_CLEANED] is True

    # The rename runs once: an ID that the user sets later stays.
    entities.async_update_entity(NEW_MRT, new_entity_id=OLD_MRT)
    await hass.async_block_till_done()
    connects = fake_app.connects
    await fake_app.drop()
    await wait_for(hass, lambda: fake_app.connects > connects)
    await wait_for(hass, lambda: hass.states.get(OLD_MRT) is not None)
    assert entity_id(hass, "mrt") == OLD_MRT


async def test_old_ids_are_renamed_at_a_restart(
    hass: HomeAssistant, fake_app: FakeApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The upgrade path: the registry holds the old entity, no entity object
    is live, and HA shows a restored placeholder state at the old ID."""
    make_areas(hass)
    with monkeypatch.context() as old:
        old.setattr(runtime, "clean_name", lambda name, _prefixes: name.strip())
        old.setattr(runtime.HagentRuntime, "_clean_output_ids", lambda *_: None)
        fake_app.agents = [agent(devices=[FUSION], outputs=OUTPUTS[:1])]
        entry = await setup_entry(hass, fake_app)
        await wait_for(hass, lambda: hass.states.get(OLD_AH) is not None)
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    hass.states.async_set(OLD_AH, "unavailable", {"restored": True})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await wait_for(hass, lambda: entity_id(hass, "ah") == NEW_AH)
    await wait_for(
        hass,
        lambda: (s := hass.states.get(NEW_AH)) is not None and s.state == "Hall",
    )
    assert hass.states.get(OLD_AH) is None


async def test_a_taken_clean_id_keeps_the_old_id(
    hass: HomeAssistant,
    fake_app: FakeApp,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Another entity has the clean ID: the old ID stays, not a "_2" ID."""
    make_areas(hass)
    with monkeypatch.context() as old:
        old.setattr(runtime, "clean_name", lambda name, _prefixes: name.strip())
        old.setattr(runtime.HagentRuntime, "_clean_output_ids", lambda *_: None)
        fake_app.agents = [agent(devices=[FUSION, HEATING], outputs=OUTPUTS[:2])]
        await setup_entry(hass, fake_app)
        await wait_for(hass, lambda: entity_id(hass, "mrt") is not None)
        assert entity_id(hass, "ah") == OLD_AH
    entities = er.async_get(hass)
    other = entities.async_get_or_create(
        "sensor",
        "test",
        "other",
        suggested_object_id=NEW_AH.removeprefix("sensor."),
    )
    assert other.entity_id == NEW_AH

    await fake_app.drop()
    await wait_for(hass, lambda: entity_id(hass, "mrt") == NEW_MRT)
    assert entity_id(hass, "ah") == OLD_AH
    entry = entities.async_get(OLD_AH)
    assert entry is not None
    assert entry.options[DOMAIN][NAMES_CLEANED] is True
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert f"hagent: kept {OLD_AH}; the clean ID {NEW_AH} is not available" in (
        warnings
    )
    assert any(f"renamed {OLD_MRT} to {NEW_MRT}" in m for m in warnings)
