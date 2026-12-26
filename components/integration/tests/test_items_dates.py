"""The date, time and datetime inputs (TASK-272).

These tests also run on HA Core 2026.11 (``tests/world.py``)."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.const import STATE_UNKNOWN
from homeassistant.util import dt as dt_util

from .world import World, item, survives_garbage

DAY = item("day", "date", value="2026-03-04", entity_category="config")
WAKE = item("wake", "time", value="06:30:00")
START = item("start", "datetime", value="2026-03-04T10:00:00+02:00")


@pytest.mark.parametrize("good", [DAY, WAKE, START], ids=lambda good: good["key"])
async def test_a_bad_date_or_time_stops_no_entity(
    world: World, caplog: pytest.LogCaptureFixture, good: dict[str, Any]
) -> None:
    await survives_garbage(world, caplog, "input", good)


async def test_the_dates_show_the_value_of_the_app(world: World) -> None:
    await world.push(inputs=[DAY, WAKE, START])
    assert world.state("input", "date", "day").state == "2026-03-04"
    assert world.state("input", "time", "wake").state == "06:30:00"
    start = world.state("input", "datetime", "start")
    assert start.state == "2026-03-04T08:00:00+00:00"
    none = {"value": None, "value_at": None}
    await world.push(inputs=[each | none for each in (DAY, WAKE, START)])
    assert world.state("input", "date", "day").state == STATE_UNKNOWN
    assert world.state("input", "time", "wake").state == STATE_UNKNOWN
    assert world.state("input", "datetime", "start").state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("domain", "key", "data", "sent"),
    [
        ("date", "day", {"date": "2027-01-02"}, "2027-01-02"),
        ("time", "wake", {"time": "07:15"}, "07:15:00"),
        (
            "datetime",
            "start",
            {"datetime": "2027-06-01T09:00:00+02:00"},
            "2027-06-01T07:00:00+00:00",
        ),
        # HA reads a time without an offset in its own time zone.
        (
            "datetime",
            "start",
            {"datetime": "2027-06-01 09:00:00"},
            "2027-06-01T08:00:00+00:00",
        ),
    ],
)
async def test_a_new_date_sends_one_command(
    world: World, domain: str, key: str, data: dict[str, Any], sent: str
) -> None:
    before = dt_util.get_default_time_zone()
    await world.hass.config.async_set_time_zone("Europe/London")
    try:
        await world.push(inputs=[DAY, WAKE, START])
        assert await world.sent(domain, "set_value", key, data) == sent
    finally:
        dt_util.set_default_time_zone(before)
