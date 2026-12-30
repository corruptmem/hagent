"""TASK-293.15: a refused secret starts the re-authentication flow of HA."""

from __future__ import annotations

from typing import Any

import pytest
from custom_components.hagent.const import CONF_SECRET, DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from .conftest import FakeApp, make_entry, setup_entry, wait_for

NEW = "new-secret-0123456789abcdefghijklmnopqrstuvwxyz"


def flows(hass: HomeAssistant) -> list[Any]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == SOURCE_REAUTH
    ]


def issue(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    ident = f"config_entry_reauth_{DOMAIN}_{entry.entry_id}"
    return ir.async_get(hass).async_get_issue("homeassistant", ident)


def unique_ids(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, str]:
    found = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    return {e.entity_id: e.unique_id for e in found}


async def refused(hass: HomeAssistant, app: FakeApp) -> MockConfigEntry:
    """An entry whose app makes a new secret and closes the link."""
    entry = await setup_entry(hass, app)
    await wait_for(hass, lambda: bool(entry.runtime_data.agents))
    app.secret = NEW
    await app.drop()
    await wait_for(hass, lambda: bool(flows(hass)))
    return entry


async def submit(hass: HomeAssistant, secret: str) -> Any:
    [flow] = flows(hass)
    return await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_SECRET: secret}
    )


async def test_the_new_secret_opens_the_link_again(
    hass: HomeAssistant, fake_app: FakeApp, caplog: pytest.LogCaptureFixture
) -> None:
    entry = await refused(hass, fake_app)
    before = unique_ids(hass, entry)
    assert before
    # One flow and one repair issue, also after more tries.
    count = fake_app.refused
    await wait_for(hass, lambda: fake_app.refused >= count + 2)
    [flow] = flows(hass)
    assert flow["step_id"] == "reauth_confirm"
    assert issue(hass, entry) is not None

    result = await submit(hass, "wrong")
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    assert result["description_placeholders"]["host"] == "127.0.0.1"
    assert result["description_placeholders"]["port"] == str(fake_app.port)

    old = entry.runtime_data
    result = await submit(hass, NEW)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await wait_for(hass, lambda: entry.runtime_data is not old)
    await wait_for(hass, lambda: entry.runtime_data.connected)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data == {"host": "127.0.0.1", "port": fake_app.port, CONF_SECRET: NEW}
    assert unique_ids(hass, entry) == before
    assert flows(hass) == []
    assert issue(hass, entry) is None
    assert len(fake_app.sockets) == 1
    # HA 2026.12 refuses a reload by the flow of an entry with an update listener.
    assert "has an update listener" not in caplog.text


async def test_the_entry_follows_a_new_installation_id(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """A restore with a new identity: the entry keeps its entities."""
    fake_app.installation_id = "installation-1"
    entry = await refused(hass, fake_app)
    before = unique_ids(hass, entry)
    fake_app.installation_id = "installation-2"
    assert (await submit(hass, NEW))["reason"] == "reauth_successful"
    await wait_for(hass, lambda: entry.runtime_data.connected)
    assert entry.unique_id == "installation-2"
    assert unique_ids(hass, entry) == before


async def test_two_entries_never_have_the_same_app(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    entry = await refused(hass, fake_app)
    other = MockConfigEntry(domain=DOMAIN, unique_id="installation-2")
    other.add_to_hass(hass)
    data = dict(entry.data)
    fake_app.installation_id = "installation-2"
    result = await submit(hass, NEW)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert (dict(entry.data), entry.unique_id) == (data, "installation-1")


async def test_the_flow_goes_when_the_app_takes_the_secret_again(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    entry = await refused(hass, fake_app)
    fake_app.secret = entry.data[CONF_SECRET]
    await wait_for(hass, lambda: entry.runtime_data.connected)
    await wait_for(hass, lambda: flows(hass) == [])
    assert issue(hass, entry) is None


async def test_a_second_set_up_by_hand_also_takes_the_new_secret(
    hass: HomeAssistant, fake_app: FakeApp, caplog: pytest.LogCaptureFixture
) -> None:
    entry = await refused(hass, fake_app)
    old = entry.runtime_data
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
        data={"host": "127.0.0.1", "port": fake_app.port, CONF_SECRET: NEW},
    )
    assert result["reason"] == "already_configured"
    await wait_for(hass, lambda: entry.runtime_data is not old)
    await wait_for(hass, lambda: entry.runtime_data.connected)
    assert flows(hass) == []
    assert "has an update listener" not in caplog.text


async def test_an_app_that_is_down_asks_for_no_secret(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    entry = make_entry(fake_app)
    await fake_app.stop()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await wait_for(hass, lambda: entry.runtime_data.client.last_error is not None)
    await hass.async_block_till_done()
    assert flows(hass) == []
