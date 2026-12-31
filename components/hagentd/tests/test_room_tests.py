"""TASK-304: the parts of the room tests that need no playground. The talks run in
``components/playground/tests/test_room_tests_e2e.py``."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from playground_programs import load

report = load("room_tests/report")
run = load("room_tests/run")

KEY = "sk-canary-0123456789-of-the-room-tests"


@pytest.mark.parametrize("leak", [KEY, f"data: ...{KEY[-12:]}"])
def test_a_report_with_a_key_shows_only_the_reason(leak: str) -> None:
    text = "# Room tests\n\n> **Heating** (agent): "
    assert report.without_keys(text + "Hi", [KEY]) == text + "Hi"
    found = report.without_keys(text + leak, [KEY])
    assert found == "withheld: the provider sent the key back"


@pytest.mark.parametrize("hour", [0, 23])
def test_the_budget_day_does_not_end_in_a_run(hour: int) -> None:
    now = datetime(2026, 12, 31, hour, 30, tzinfo=UTC)
    assert now.astimezone(ZoneInfo(run.morning(now))).hour == 9
