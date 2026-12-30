"""TASK-293.15: a refused secret starts the re-authentication flow of HA."""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp
import pytest
from custom_components.hagent import config_flow
from custom_components.hagent.const import CONF_SECRET, DOMAIN
from custom_components.hagent.link import link_url, open_link
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant_custom_component.common import MockConfigEntry

from .conftest import FakeApp, agent, make_entry, setup_entry, wait_for

REPLACE = "reauth_replace"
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


async def replace(hass: HomeAssistant, yes: bool = True) -> Any:
    [flow] = flows(hass)
    return await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"replace": yes}
    )


async def test_the_entry_follows_a_new_installation_id(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """A restore with a new identity has the same agents: nothing goes."""
    entry = await refused(hass, fake_app)
    before = unique_ids(hass, entry)
    fake_app.installation_id = "installation-2"
    result = await submit(hass, NEW)
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, REPLACE)
    assert result["description_placeholders"]["old"] == "installation-1"
    assert result["description_placeholders"]["new"] == "installation-2"
    assert result["description_placeholders"]["goes"] == "- Nothing"
    assert entry.unique_id == "installation-1"
    assert (await replace(hass))["reason"] == "reauth_successful"
    await wait_for(hass, lambda: entry.runtime_data.connected)
    assert entry.unique_id == "installation-2"
    assert unique_ids(hass, entry) == before


# aiohttp starts its heartbeat timer again when a frame comes during ``close``. The
# timer finds the closed connection later, and does nothing.
LATE_FRAME = pytest.mark.parametrize("expected_lingering_timers", [True])


@LATE_FRAME
@pytest.mark.parametrize("secret", [NEW, None], ids=["new-secret", "same-secret"])
async def test_another_app_removes_nothing_without_a_confirmation(
    hass: HomeAssistant, fake_app: FakeApp, secret: str | None
) -> None:
    fake_app.agents = [agent(), agent(id="agent-2", name="Garden")]
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: len(entry.runtime_data.agents) == 2)
    await hass.async_block_till_done()
    before = unique_ids(hass, entry)
    of_first = [i for i in before.values() if i.startswith("agent-1_")]
    of_second = [i for i in before.values() if i.startswith("agent-2_")]
    lost = "agent-1_output_room"
    assert lost in of_first
    fake_app.installation_id = "installation-2"
    # The first agent has one output less, and the second one is gone.
    kept = [o for o in agent()["outputs"] if o["key"] != "room"]
    fake_app.agents = [agent(outputs=kept)]
    if secret is not None:
        fake_app.secret = secret
    await fake_app.drop()
    await wait_for(hass, lambda: bool(flows(hass)))
    if secret is not None:
        await submit(hass, secret)
    [flow] = flows(hass)
    assert flow["step_id"] == REPLACE
    # More tries of the link change nothing either.
    count = fake_app.connects + fake_app.refused
    await wait_for(hass, lambda: fake_app.connects + fake_app.refused >= count + 2)
    assert not entry.runtime_data.connected

    result = await replace(hass, yes=False)
    assert result["errors"] == {"base": "not_confirmed"}
    assert result["description_placeholders"]["goes"] == (
        f"- Garden: the device and {len(of_second)} entities\n- Heating: 1 entity"
    )
    assert unique_ids(hass, entry) == before
    assert entry.unique_id == "installation-1"

    assert (await replace(hass))["reason"] == "reauth_successful"
    await wait_for(hass, lambda: entry.runtime_data.connected)
    await hass.async_block_till_done()
    left = set(unique_ids(hass, entry).values())
    assert left == set(before.values()) - {*of_second, lost}
    assert flows(hass) == []


async def test_the_warning_comes_again_when_more_goes(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    entry = await refused(hass, fake_app)
    before = unique_ids(hass, entry)
    fake_app.installation_id = "installation-2"
    assert (await submit(hass, NEW))["step_id"] == REPLACE
    fake_app.agents = []
    result = await replace(hass)
    assert result["type"] is FlowResultType.FORM
    assert "- Heating: the device and" in result["description_placeholders"]["goes"]
    assert unique_ids(hass, entry) == before
    assert (await replace(hass))["reason"] == "reauth_successful"


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    """Hold the first check of a secret: it is done, but its step does not go on."""
    done, go = asyncio.Event(), asyncio.Event()
    check = config_flow.open_link

    async def slow(session: Any, url: str, secret: str, **more: Any) -> Any:
        found = await check(session, url, secret, **more)
        if not done.is_set():
            done.set()
            await go.wait()
        return found

    monkeypatch.setattr(config_flow, "open_link", slow)
    return done, go


@pytest.mark.parametrize("change", ["secret", "host", "removed", "old-secret"])
async def test_a_late_step_does_not_write_over_a_newer_change(
    hass: HomeAssistant,
    fake_app: FakeApp,
    held: tuple[asyncio.Event, asyncio.Event],
    change: str,
) -> None:
    done, go = held
    entry = await refused(hass, fake_app)
    first = asyncio.create_task(submit(hass, NEW))
    await done.wait()
    newest = "newest-secret-0123456789abcdefghijklmnopqrst"
    old = dict(entry.data)
    if change == "secret":
        fake_app.secret = newest
        assert (await submit(hass, newest))["reason"] == "reauth_successful"
        await wait_for(hass, lambda: entry.runtime_data.connected)
    elif change == "host":
        hass.config_entries.async_update_entry(entry, data={**old, "port": 1})
    elif change == "removed":
        await hass.config_entries.async_remove(entry.entry_id)
    else:
        # The app takes the old secret again: the link is open.
        fake_app.secret = old[CONF_SECRET]
        await wait_for(hass, lambda: entry.runtime_data.connected)
    data = dict(entry.data)
    go.set()
    result = await first
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "entry_changed")
    await hass.async_block_till_done()
    assert dict(entry.data) == data
    if change == "secret":
        assert data[CONF_SECRET] == newest
        assert entry.runtime_data.connected


async def test_a_second_entry_for_the_same_address_is_refused(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """The link of the first entry then has another app: the user repairs it."""
    entry = await refused(hass, fake_app)
    fake_app.installation_id = "installation-2"
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
        data={"host": "127.0.0.1", "port": fake_app.port, CONF_SECRET: NEW},
    )
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "same_address")
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert len(flows(hass)) == 1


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


@LATE_FRAME
async def test_a_stop_before_the_hello_closes_the_connection(
    hass: HomeAssistant, fake_app: FakeApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unload can come while the client waits for the hello."""
    opened: list[aiohttp.ClientWebSocketResponse] = []
    waits = asyncio.Event()

    async def receive(ws: aiohttp.ClientWebSocketResponse, **_more: Any) -> None:
        opened.append(ws)
        waits.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(aiohttp.ClientWebSocketResponse, "receive", receive)
    session = async_get_clientsession(hass)
    url = link_url("127.0.0.1", fake_app.port)
    task = asyncio.create_task(open_link(session, url, fake_app.secret))
    await waits.wait()
    monkeypatch.undo()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert opened[0].closed
