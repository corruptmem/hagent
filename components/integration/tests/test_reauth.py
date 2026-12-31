"""TASK-293.15: a refused secret starts the re-authentication flow of HA."""

from __future__ import annotations

import asyncio
import itertools
from typing import Any

import pytest
from custom_components.hagent import config_flow
from custom_components.hagent.const import CONF_SECRET, DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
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


def registry(hass: HomeAssistant, entry: MockConfigEntry) -> tuple[Any, ...]:
    """All that HA keeps for the entry."""
    return (
        entry.unique_id,
        dict(entry.data),
        dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id),
        er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id),
    )


def notice(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"another_app_{entry.entry_id}")


async def add(hass: HomeAssistant, app: FakeApp, secret: str = NEW) -> Any:
    """Add integration, by hand."""
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
        data={"host": "127.0.0.1", "port": app.port, CONF_SECRET: secret},
    )


# aiohttp starts its heartbeat timer again when a frame comes during ``close``. The
# timer finds the closed connection later, and does nothing.
LATE_FRAME = pytest.mark.parametrize("expected_lingering_timers", [True])


@LATE_FRAME
async def test_another_app_with_the_same_secret_changes_nothing(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: bool(entry.runtime_data.agents))
    await hass.async_block_till_done()
    before, agents = registry(hass, entry), fake_app.agents
    fake_app.installation_id, fake_app.agents = "installation-2", []
    count = fake_app.connects
    await fake_app.drop()
    await wait_for(hass, lambda: fake_app.connects >= count + 3)
    assert not entry.runtime_data.connected
    assert notice(hass, entry) is not None
    # A new secret does not help, so HA does not ask for one.
    assert flows(hass) == []
    assert registry(hass, entry) == before

    # The first app comes back.
    fake_app.installation_id, fake_app.agents = "installation-1", agents
    await wait_for(hass, lambda: entry.runtime_data.connected)
    assert notice(hass, entry) is None
    assert registry(hass, entry) == before


async def test_the_repair_refuses_another_app(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    entry = await refused(hass, fake_app)
    before = registry(hass, entry)
    fake_app.installation_id, fake_app.agents = "installation-2", []
    result = await submit(hass, NEW)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "another_app")
    await hass.async_block_till_done()
    assert registry(hass, entry) == before


@LATE_FRAME
@pytest.mark.parametrize("ident", [None, "", 5], ids=["none", "empty", "number"])
async def test_a_hello_without_an_installation_id_is_a_protocol_error(
    hass: HomeAssistant, fake_app: FakeApp, ident: Any
) -> None:
    entry = await refused(hass, fake_app)
    before = registry(hass, entry)
    fake_app.hello_extra, fake_app.agents = {"installation_id": ident}, []
    # The repair, Add integration and the link itself.
    assert (await submit(hass, NEW))["errors"] == {"base": "protocol"}
    assert (await add(hass, fake_app))["errors"] == {"base": "protocol"}
    fake_app.secret = entry.data[CONF_SECRET]
    count = fake_app.connects
    await wait_for(hass, lambda: fake_app.connects >= count + 2)
    assert not entry.runtime_data.connected
    assert registry(hass, entry) == before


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


@pytest.mark.parametrize(
    ("step", "change"),
    [
        *itertools.product(["repair", "add"], ["secret", "host", "removed"]),
        # The app takes the old secret again: the repair is over.
        ("repair", "old-secret"),
    ],
)
async def test_a_late_step_does_not_write_over_a_newer_change(
    hass: HomeAssistant,
    fake_app: FakeApp,
    held: tuple[asyncio.Event, asyncio.Event],
    step: str,
    change: str,
) -> None:
    done, go = held
    entry = await refused(hass, fake_app)
    late = submit(hass, NEW) if step == "repair" else add(hass, fake_app)
    first = asyncio.create_task(late)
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
        fake_app.secret = old[CONF_SECRET]
        await wait_for(hass, lambda: entry.runtime_data.connected)
    data = dict(entry.data)
    go.set()
    result = await first
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "entry_changed")
    await hass.async_block_till_done()
    assert dict(entry.data) == data
    left = [] if change == "removed" else [entry]
    assert hass.config_entries.async_entries(DOMAIN) == left
    if change == "secret":
        assert data[CONF_SECRET] == newest
        assert entry.runtime_data.connected


@pytest.mark.parametrize("known", [False, True], ids=["new-app", "known-app"])
async def test_no_two_entries_have_the_same_address(
    hass: HomeAssistant, fake_app: FakeApp, known: bool
) -> None:
    """Another app now answers at the address of the first entry."""
    entry = await refused(hass, fake_app)
    fake_app.installation_id = "installation-2"
    if known:
        make_entry(fake_app, port=1).add_to_hass(hass)
    entries = hass.config_entries.async_entries(DOMAIN)
    before = [registry(hass, found) for found in entries]
    result = await add(hass, fake_app)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "same_address")
    await hass.async_block_till_done()
    assert hass.config_entries.async_entries(DOMAIN) == entries
    assert [registry(hass, found) for found in entries] == before
    assert entry in entries
