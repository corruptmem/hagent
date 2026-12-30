"""The sensor "Cost today" and its long-term statistics in HA."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from custom_components.hagent.const import DOMAIN
from custom_components.hagent.link import LinkClient
from custom_components.hagent.runtime import HagentRuntime
from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder import Recorder, get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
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


async def test_the_sum_grows_by_the_spend_of_each_day(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    fake_app: FakeApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def run(_client: LinkClient) -> None:
        """No link: its timers would see the jumps of the clock."""

    monkeypatch.setattr(LinkClient, "run", run)
    monkeypatch.setattr(LinkClient, "connected", True)
    entry = await setup_entry(hass, fake_app)
    entry.runtime_data.on_hello({"revision": 24, "agents": [agent(cost_today_usd=0.0)]})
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
        at = DAY + timedelta(days=day, hours=hour)
        with freeze_time(at) as clock:
            sums.append(await five_minutes(hass, entry.runtime_data, clock, values))
    # The spend of the days is 0.75, 1.25, 0.5, 0 and 0.125.
    assert sums == pytest.approx([0.5, 0.75, 1.0, 2.0, 2.5, 2.5, 2.625])


async def five_minutes(
    hass: HomeAssistant,
    runtime: HagentRuntime,
    clock: FrozenDateTimeFactory,
    values: list[float],
) -> float:
    """Give the sensor each value, one second apart. Return the sum of the
    statistics of these five minutes."""
    start = dt_util.utcnow()
    day = start.replace(hour=0).isoformat()
    for value in values:
        clock.tick(1)
        snapshot = agent(cost_today_usd=value, cost_day_start=day)
        runtime.on_message({"type": "agent", "agent": snapshot})
        await hass.async_block_till_done()
        state = cost_state(hass)
        assert float(state.state) == value
        assert state.attributes["last_reset"] == day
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
    total = found["sum"]
    assert total is not None
    return total


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"cost_day_start": "2026-12-29T00:00:00+02:00"}, "2026-12-28T22:00:00+00:00"),
        # An app before revision 24 sends no field.
        ({}, None),
        ({"cost_day_start": None}, None),
        ({"cost_day_start": "2026-12-29T00:00:00"}, None),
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
    snapshot = agent()
    snapshot.pop("cost_day_start", None)
    fake_app.agents = [snapshot | changes]
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: bool(entry.runtime_data.agents))
    await hass.async_block_till_done()
    state = cost_state(hass)
    assert float(state.state) == 0.0125
    assert state.attributes.get("last_reset") == expected
