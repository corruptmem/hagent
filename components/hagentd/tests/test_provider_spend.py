"""The provider spend next to the recorded spend (TASK-293.12)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from aiohttp.test_utils import make_mocked_request
from hagent_app.http.errors import ApiError
from hagent_app.providers.api import UsageApi
from hagent_app.providers.spend import SpendLedger
from hagent_app.storage import Database

DAY = "2026-12-07"
BEFORE = "2026-12-06"
KEY = "sk-or-test-secret"


class Ledger:
    """A ledger with a clock and a threshold that the test sets."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.now = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
        self.limit = 1.0
        self.changes = 0
        self.ledger = SpendLedger(db, lambda: self.limit, clock=lambda: self.now)
        self.ledger.on_change = self._changed

    def _changed(self) -> None:
        self.changes += 1

    async def read(self, at: str, used: float, key: str = KEY) -> None:
        """A read at ``at`` (day and time) with ``total_usage`` ``used``."""
        self.now = datetime.fromisoformat(f"{at}+00:00")
        await self.ledger.add(used, key)

    async def call(self, day: str, ended: str, usd: float, **row: Any) -> None:
        """A recorded call of the budget day ``day``."""
        values = {
            "started_at": f"{ended}+00:00",
            "finished_at": f"{ended}+00:00",
            "budget_day": day,
            "provider": "openrouter",
            "call_type": "chat",
            "model": "m",
            "status": "ok",
            "input_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "output_tokens": 0,
            "cost_pusd": round(usd * 10**12),
            "cost_source": "provider",
            "reserved_pusd": 0,
            **row,
        }

        def run(conn: sqlite3.Connection) -> None:
            names = ", ".join(values)
            marks = ", ".join("?" * len(values))
            sql = f"INSERT INTO provider_calls ({names}) VALUES ({marks})"  # noqa: S608
            with conn:
                conn.execute(sql, tuple(values.values()))

        await self.db.run(run)

    async def days(self, days: int = 7) -> dict[str, tuple[float | None, float]]:
        """The provider spend and the recorded spend of each day of OpenRouter."""
        data = await self.ledger.report(days)
        return {
            d["day"]: (d["provider_usd"], d["recorded_usd"])
            for p in data["providers"]
            if p["provider"] == "openrouter"
            for d in p["days"]
        }

    async def times(self) -> list[tuple[str | None, str | None]]:
        """The interval of each day of OpenRouter."""
        [found] = (await self.ledger.report(7))["providers"]
        return [(d["since"], d["until"]) for d in found["days"]]

    def status(self) -> dict[str, Any]:
        return self.ledger.status()


@pytest.fixture
async def ledger(tmp_path: Path) -> AsyncIterator[Ledger]:
    db = await Database.open(tmp_path / "hagent.db")
    yield Ledger(db)
    await db.close()


async def test_each_read_adds_its_change_to_the_budget_day(ledger: Ledger) -> None:
    await ledger.read(f"{BEFORE} 09:00", 100.0)
    # One read is no interval, so there is nothing to compare.
    assert await ledger.days() == {BEFORE: (None, 0.0)}
    assert ledger.status()["differs"] is None
    await ledger.read(f"{BEFORE} 09:15", 100.5)
    await ledger.read(f"{BEFORE} 23:45", 102.0)
    # The first read of a day ends the day before.
    await ledger.read(f"{DAY} 00:00:02", 102.25)
    assert await ledger.days() == {BEFORE: (2.25, 0.0), DAY: (None, 0.0)}
    await ledger.read(f"{DAY} 00:15", 103.0)
    assert await ledger.days() == {BEFORE: (2.25, 0.0), DAY: (0.75, 0.0)}
    assert await ledger.times() == [
        (f"{BEFORE}T09:00:00+00:00", f"{DAY}T00:00:02+00:00"),
        (f"{DAY}T00:00:02+00:00", f"{DAY}T00:15:00+00:00"),
    ]


async def test_a_call_over_midnight_counts_one_time_on_both_sides(
    ledger: Ledger,
) -> None:
    """The budget day of a call is the day of its start. The comparison uses its end."""
    await ledger.read(f"{BEFORE} 23:45", 100.0)
    await ledger.read(f"{DAY} 00:00:01", 100.0)
    await ledger.call(BEFORE, f"{DAY}T00:01:00", 1.25)
    await ledger.read(f"{DAY} 00:15", 101.25)
    assert await ledger.days() == {BEFORE: (0.0, 0.0), DAY: (1.25, 1.25)}
    assert ledger.status()["differs"] is False


async def test_the_table_never_holds_the_key(ledger: Ledger) -> None:
    await ledger.read(f"{DAY} 09:00", 100.0)
    rows = await ledger.db.run(
        lambda c: c.execute("SELECT * FROM provider_spend").fetchall()
    )
    assert KEY not in str([tuple(r) for r in rows])


async def test_a_higher_provider_spend_differs_until_the_day_after(
    ledger: Ledger,
) -> None:
    assert ledger.status()["differs"] is None
    await ledger.read(f"{BEFORE} 00:00:01", 100.0)
    await ledger.read(f"{BEFORE} 00:15", 100.0)
    assert (ledger.status()["differs"], ledger.changes) == (False, 1)
    await ledger.call(BEFORE, f"{BEFORE}T10:00:00", 2.0)
    # The same provider spend and less than the setting: no difference.
    await ledger.read(f"{BEFORE} 11:00", 103.0)
    assert (ledger.status()["differs"], ledger.changes) == (False, 1)
    await ledger.read(f"{BEFORE} 12:00", 103.5)
    assert ledger.status() == {
        "differs": True,
        "day": BEFORE,
        "provider_usd": 3.5,
        "recorded_usd": 2.0,
        "threshold_usd": 1.0,
    }
    assert ledger.changes == 2
    # The same values send nothing.
    await ledger.read(f"{BEFORE} 12:15", 103.5)
    assert ledger.changes == 2
    # It stays for the next day, and then it goes.
    await ledger.read(f"{DAY} 00:00:01", 103.5)
    await ledger.read(f"{DAY} 12:00", 103.5)
    assert ledger.status()["differs"] is True
    await ledger.read("2026-12-08 00:00:01", 103.5)
    assert (ledger.status()["differs"], ledger.changes) == (False, 3)


# ------------------------------------------------------------- the watcher


async def test_the_route_gives_the_report(providers_env: Any) -> None:
    env = await providers_env()
    await env.component.credits.on_read(10.0, KEY)
    api = UsageApi(env.component)
    response = await api.providers(make_mocked_request("GET", "/api/usage/providers"))
    data = json.loads(cast("bytes", response.body))
    assert data == await env.component.spend.report(7)
    assert data["providers"][0]["provider"] == "openrouter"
    for days in ("0", "367", "x", "-1"):
        request = make_mocked_request("GET", f"/api/usage/providers?days={days}")
        with pytest.raises(ApiError) as err:
            await api.providers(request)
        assert (err.value.status, err.value.code) == (400, "invalid_query")


# ---------------------------------------------------------------- the link
