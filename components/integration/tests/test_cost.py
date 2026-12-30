"""The sensor "Cost today" and its long-term statistics in HA."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from custom_components.hagent.const import DOMAIN
from custom_components.hagent.link import LinkClient
from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder import Recorder, get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import restore_state
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
    do_adhoc_statistics,
)
from pytest_homeassistant_custom_component.typing import RecorderInstanceContextManager

from .conftest import FakeApp, agent, setup_entry, wait_for

# In the future: the set-up of the test runs with the real clock.
DAY = datetime(2040, 1, 2, tzinfo=UTC)


@pytest.fixture
async def mock_recorder_before_hass(
    async_test_recorder: RecorderInstanceContextManager,
) -> None:
    """Set up the recorder before HA, as the plugin asks."""


def cost_state(hass: HomeAssistant) -> State:
    found = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, "agent-1_cost_today"
    )
    assert found is not None
    state = hass.states.get(found)
    assert state is not None
    return state


@pytest.fixture
def no_link(monkeypatch: pytest.MonkeyPatch) -> None:
    """No link: its timers would see the jumps of the clock. The tests give the
    messages to the runtime."""

    async def run(_client: LinkClient) -> None:
        """Connect to nothing."""

    monkeypatch.setattr(LinkClient, "run", run)
    monkeypatch.setattr(LinkClient, "connected", True)


def snapshot(value: float, day: str | None) -> dict[str, Any]:
    """The agent with its spend. An app before revision 24 sends no day."""
    found = agent(cost_today_usd=value, cost_day_start=day)
    if day is None:
        del found["cost_day_start"]
    return found


async def send(
    hass: HomeAssistant, entry: MockConfigEntry, value: float, day: str | None
) -> None:
    message = {"type": "agent", "agent": snapshot(value, day)}
    entry.runtime_data.on_message(message)
    await hass.async_block_till_done()
    assert float(cost_state(hass).state) == value


async def total(
    hass: HomeAssistant, clock: FrozenDateTimeFactory, start: datetime
) -> float:
    """The sum of the statistics of the five minutes from ``start``."""
    entity_id = cost_state(hass).entity_id
    clock.move_to(start + timedelta(minutes=5))
    await async_wait_recording_done(hass)
    do_adhoc_statistics(hass, start=start)
    await async_wait_recording_done(hass)
    rows = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        start,
        None,
        {entity_id},
        "5minute",
        None,
        {"sum"},
    )
    [found] = rows[entity_id]
    result = found["sum"]
    assert result is not None
    return result


async def restart(
    hass: HomeAssistant, entry: MockConfigEntry, *, old: float | None = None
) -> None:
    """Restart HA, as far as the entity can see it. ``old``: an integration that
    knows no ``last_reset`` runs in between and shows this value.

    HA sets up an entry with timers, so the clock must run."""
    entity_id = cost_state(hass).entity_id
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    if old is not None:
        attributes = {
            "state_class": "total",
            "device_class": "monetary",
            "unit_of_measurement": "USD",
        }
        hass.states.async_set(entity_id, str(old), attributes)
        await hass.async_block_till_done()
    # HA writes these states to the disk, and reads them at the next start.
    data = restore_state.async_get(hass)
    data.last_states = {
        found.state.entity_id: found for found in data.async_get_stored_states()
    }
    hass.states.async_remove(entity_id)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_sum_grows_by_the_spend_of_each_day(
    recorder_mock: Recorder, hass: HomeAssistant, fake_app: FakeApp, no_link: None
) -> None:
    entry = await setup_entry(hass, fake_app)
    hello = {"revision": 24, "agents": [agent(cost_today_usd=0.0)]}
    entry.runtime_data.on_hello(hello)
    await hass.async_block_till_done()
    sums = []
    # The day, the hour and the values of the sensor in five minutes.
    for day, hour, values in (
        (0, 9, [0.0, 0.1, 0.5]),
        (0, 20, [0.75]),
        # Each day starts at 0, also a day with a higher spend than the last one.
        (1, 1, [0.0, 0.25]),
        (1, 9, [1.25]),
        # HA can miss the 0.
        (2, 9, [0.5]),
        (3, 9, [0.0]),
        (4, 9, [0.0, 0.125]),
    ):
        start = DAY + timedelta(days=day, hours=hour)
        begin = (DAY + timedelta(days=day)).isoformat()
        with freeze_time(start) as clock:
            for value in values:
                clock.tick(1)
                await send(hass, entry, value, begin)
                assert cost_state(hass).attributes["last_reset"] == begin
            sums.append(await total(hass, clock, start))
    # The spend of the days is 0.75, 1.25, 0.5, 0 and 0.125.
    assert sums == pytest.approx([0.5, 0.75, 1.0, 2.0, 2.5, 2.5, 2.625])


@pytest.mark.parametrize("rollback", ["app", "integration"])
async def test_an_update_during_the_day_counts_the_day_once(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    fake_app: FakeApp,
    no_link: None,
    rollback: str,
) -> None:
    """HA takes a new ``last_reset`` for a new cycle, also when the old state had
    none. The sensor therefore waits for the next budget day."""
    entry = await setup_entry(hass, fake_app)
    entry.runtime_data.on_hello({"revision": 23, "agents": [snapshot(0.0, None)]})
    await hass.async_block_till_done()
    first, second, third = ((DAY + timedelta(days=n)).isoformat() for n in range(3))
    sums = []

    async def at(day: int, hour: int, value: float, begin: str | None) -> None:
        start = DAY + timedelta(days=day, hours=hour)
        with freeze_time(start) as clock:
            clock.tick(1)
            await send(hass, entry, value, begin)
            sums.append(await total(hass, clock, start))

    # The old integration, or an old app.
    await at(0, 8, 0.0, None)
    await restart(hass, entry, old=0.5)
    with freeze_time(DAY + timedelta(hours=9)):
        entry.runtime_data.on_hello({"revision": 24, "agents": [snapshot(0.5, first)]})
        await hass.async_block_till_done()
    # The update.
    await at(0, 10, 0.75, first)
    # The way back, and the second update.
    if rollback == "app":
        await at(0, 11, 1.0, None)
    else:
        await restart(hass, entry, old=1.0)
        with freeze_time(DAY + timedelta(hours=11)):
            again = {"revision": 24, "agents": [snapshot(1.0, first)]}
            entry.runtime_data.on_hello(again)
        await at(0, 11, 1.0, first)
    await at(0, 12, 1.25, first)
    assert "last_reset" not in cost_state(hass).attributes
    assert sums == pytest.approx([0.0, 0.75, 1.0, 1.25])
    # The next day starts a cycle, and a restart of HA does not end it.
    await at(1, 9, 0.25, second)
    await restart(hass, entry)
    with freeze_time(DAY + timedelta(days=1, hours=10)):
        hello = {"revision": 24, "agents": [snapshot(0.25, second)]}
        entry.runtime_data.on_hello(hello)
        await hass.async_block_till_done()
    assert cost_state(hass).attributes["last_reset"] == second
    await at(1, 11, 0.5, second)
    # HA was off at midnight: the first connection is on another budget day.
    await restart(hass, entry)
    with freeze_time(DAY + timedelta(days=2, hours=9)):
        hello = {"revision": 24, "agents": [snapshot(0.125, third)]}
        entry.runtime_data.on_hello(hello)
        await hass.async_block_till_done()
    assert cost_state(hass).attributes["last_reset"] == third
    await at(2, 10, 0.25, third)
    # The spend of the days is 1.25, 0.5 and 0.25.
    assert sums[4:] == pytest.approx([1.5, 1.75, 2.0])


async def test_a_new_name_at_midnight_does_not_split_the_day(
    hass: HomeAssistant, fake_app: FakeApp, no_link: None
) -> None:
    """A new device name writes the state of the sensor. The value of the new day
    must never show without its start."""
    entry = await setup_entry(hass, fake_app)
    second = (DAY + timedelta(days=1)).isoformat()
    entry.runtime_data.on_hello(
        {"revision": 24, "agents": [snapshot(0.5, DAY.isoformat())]}
    )
    await hass.async_block_till_done()
    seen: list[tuple[str, Any]] = []

    @callback
    def record(event: Event[Any]) -> None:
        new = event.data["new_state"]
        if new is not None and new.entity_id == cost_state(hass).entity_id:
            seen.append((new.state, new.attributes.get("last_reset")))

    hass.bus.async_listen(EVENT_STATE_CHANGED, record)
    later = snapshot(0.25, second) | {"name": "Heat", "version": 9}
    entry.runtime_data.on_message({"type": "agent", "agent": later})
    await hass.async_block_till_done()
    assert set(seen) == {("0.25", second)}


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"cost_day_start": "2040-01-02T00:00:00+02:00"}, "2040-01-01T22:00:00+00:00"),
        # An app before revision 24 sends no field.
        ({}, None),
        ({"cost_day_start": None}, None),
        # The day of the first value: the sensor waits for the next one.
        ({"cost_day_start": "2026-01-01T00:00:00+00:00"}, None),
        ({"cost_day_start": "2040-01-02T00:00:00"}, None),
        ({"cost_day_start": 5}, None),
        ({"cost_day_start": "nonsense"}, None),
    ],
)
async def test_last_reset_is_the_start_of_the_budget_day_of_the_app(
    hass: HomeAssistant,
    fake_app: FakeApp,
    changes: dict[str, Any],
    expected: str | None,
) -> None:
    found = snapshot(0.25, None)
    fake_app.agents = [found]
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: bool(entry.runtime_data.agents))
    await hass.async_block_till_done()
    await send_all(hass, entry, found | {"cost_today_usd": 0.5} | changes)
    state = cost_state(hass)
    assert float(state.state) == 0.5
    assert state.attributes.get("last_reset") == expected


async def send_all(
    hass: HomeAssistant, entry: MockConfigEntry, found: dict[str, Any]
) -> None:
    entry.runtime_data.on_message({"type": "agent", "agent": found})
    await hass.async_block_till_done()
