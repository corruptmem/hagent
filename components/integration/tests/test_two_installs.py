"""Two installs of hagent in one HA, with the same agent IDs.

A restore with ``--new-identity`` makes such a copy. The unique ID of an
entity holds the agent ID, so HA gives the entities to the entry that adds
them first. The other entry must never change them.
"""

from __future__ import annotations

import copy
from collections.abc import AsyncIterator
from typing import Any

import pytest
from custom_components.hagent import const
from custom_components.hagent.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from .conftest import FakeApp, agent, setup_entry, wait_for
from .world import item

AGENT = "agent-1"


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(const, "BACKOFF_INITIAL", 0.05)
    monkeypatch.setattr(const, "BACKOFF_MAX", 0.1)


@pytest.fixture
async def copied_app(socket_enabled: None) -> AsyncIterator[FakeApp]:
    """The second install."""
    app = FakeApp()
    app.installation_id = "installation-2"
    await app.start()
    try:
        yield app
    finally:
        await app.stop()


def full(**changes: Any) -> dict[str, Any]:
    """The agent with Assist, two outputs, two inputs and a device."""
    probe = {"key": "probe", "name": "Probe", "model": None, "suggested_area": None}
    values: dict[str, Any] = {
        "assist": True,
        "outputs": [
            item("room", "sensor", value="Hall"),
            item("bell", "event", event_types=["ring"], value="ring"),
        ],
        "inputs": [
            item("boost", "switch", value=True),
            item("level", "number", value=1),
        ],
        "devices": [probe],
    }
    return agent(**(values | changes))


def on_probe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [found | {"device": "probe"} for found in items]


def owned(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, er.RegistryEntry]:
    """The registry entries of the agent entities of one config entry."""
    return {
        found.entity_id: found
        for found in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
        if found.unique_id.startswith(AGENT)
    }


def shown(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, str]:
    found = {i: hass.states.get(i) for i in owned(hass, entry)}
    return {i: s.state for i, s in found.items() if s is not None}


def everything(hass: HomeAssistant, entry: MockConfigEntry) -> tuple[Any, ...]:
    """The entities, the states and the devices of one config entry."""
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return owned(hass, entry), shown(hass, entry), {d.id: d for d in devices}


async def start(
    hass: HomeAssistant, first_app: FakeApp, second_app: FakeApp
) -> tuple[MockConfigEntry, MockConfigEntry]:
    """Both entries with the same agent. The first one has the entities."""
    for app in (first_app, second_app):
        app.revision = const.PROTOCOL_REVISION
        app.agents = [full()]
    first = await setup_entry(hass, first_app)
    await wait_for(hass, lambda: len(shown(hass, first)) >= 9)
    await hass.async_block_till_done()
    before = everything(hass, first)
    second = await setup_entry(hass, second_app)
    await wait_for(hass, lambda: AGENT in second.runtime_data.agents)
    await hass.async_block_till_done()
    assert owned(hass, second) == {}
    # The connect of the copy changes nothing in the first entry.
    assert everything(hass, first) == before
    return first, second


CHANGES: dict[str, dict[str, Any]] = {
    "an output goes": {"outputs": []},
    "an input goes": {"inputs": []},
    "Assist goes": {"assist": False},
    "an item moves": {
        "outputs": on_probe(full()["outputs"]),
        "inputs": on_probe(full()["inputs"]),
    },
    "a device goes": {"devices": []},
    "a new name": {"name": "Copy", "version": 9},
}


@pytest.mark.parametrize("connects", [False, True], ids=["message", "connect"])
@pytest.mark.parametrize("change", [*CHANGES, "the agent goes"])
async def test_a_change_of_one_entry_leaves_the_entities_of_the_other(
    hass: HomeAssistant,
    fake_app: FakeApp,
    copied_app: FakeApp,
    change: str,
    connects: bool,
) -> None:
    first, second = await start(hass, fake_app, copied_app)
    before = everything(hass, first)
    runtime = second.runtime_data
    old = runtime.agents[AGENT]
    snapshot = full(**CHANGES[change]) if change in CHANGES else None
    copied_app.agents = [] if snapshot is None else [copy.deepcopy(snapshot)]
    if connects:
        await copied_app.drop()
        await wait_for(hass, lambda: copied_app.connects == 2)
    elif snapshot is None:
        await copied_app.push({"type": "agent_removed", "agent_id": AGENT})
    else:
        await copied_app.push({"type": "agent", "agent": snapshot})
    await wait_for(hass, lambda: runtime.agents.get(AGENT) is not old)
    await hass.async_block_till_done()
    assert everything(hass, first) == before


@pytest.mark.parametrize("change", ["an output goes", "the agent goes"])
@pytest.mark.parametrize("idle", ["disabled", "unloaded"])
async def test_a_copy_does_not_take_an_entity_with_no_state(  # noqa: PLR0913, PLR0917
    hass: HomeAssistant,
    fake_app: FakeApp,
    copied_app: FakeApp,
    caplog: pytest.LogCaptureFixture,
    idle: str,
    change: str,
) -> None:
    """An entity of the first entry can have no live state: a person disabled it,
    or the entry is not loaded. It still belongs to the first entry."""
    for app in (fake_app, copied_app):
        app.revision = const.PROTOCOL_REVISION
        app.agents = [full()]
    first = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: len(shown(hass, first)) >= 9)
    await hass.async_block_till_done()
    entities = er.async_get(hass)
    ids = list(owned(hass, first))
    if idle == "unloaded":
        assert await hass.config_entries.async_unload(first.entry_id)
    else:
        for entity_id in ids:
            entities.async_update_entity(
                entity_id, disabled_by=er.RegistryEntryDisabler.USER
            )
    await hass.async_block_till_done()
    before = owned(hass, first)
    second = await setup_entry(hass, copied_app)
    await wait_for(hass, lambda: AGENT in second.runtime_data.agents)
    await hass.async_block_till_done()
    assert owned(hass, first) == before
    assert owned(hass, second) == {}
    assert "belongs to another hagent entry" in caplog.text
    old = second.runtime_data.agents[AGENT]
    if change == "the agent goes":
        await copied_app.push({"type": "agent_removed", "agent_id": AGENT})
    else:
        await copied_app.push({"type": "agent", "agent": full(outputs=[])})
    await wait_for(hass, lambda: second.runtime_data.agents.get(AGENT) is not old)
    await hass.async_block_till_done()
    assert owned(hass, first) == before
    if idle == "unloaded":
        assert await hass.config_entries.async_setup(first.entry_id)
        await wait_for(hass, lambda: "unavailable" not in shown(hass, first).values())
        assert set(shown(hass, first)) == set(ids)


async def test_the_copy_gets_the_entities_after_the_first_entry_goes(
    hass: HomeAssistant, fake_app: FakeApp, copied_app: FakeApp
) -> None:
    """The install guide gives these steps."""
    first, second = await start(hass, fake_app, copied_app)
    count = len(owned(hass, first))
    assert await hass.config_entries.async_remove(first.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(second.entry_id)
    await wait_for(hass, lambda: len(shown(hass, second)) == count)
    assert er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{AGENT}_output_room"
    ) in owned(hass, second)
