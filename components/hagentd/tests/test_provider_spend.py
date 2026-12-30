"""The provider spend next to the recorded spend (TASK-293.12)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from aiohttp.test_utils import make_mocked_request
from hagent_app.http.errors import ApiError
from hagent_app.link.protocol import spend_state
from hagent_app.providers.api import UsageApi
from hagent_app.providers.credits import CreditWatcher
from hagent_app.providers.spend import KEEP_DAYS, SpendLedger
from hagent_app.settings.model import operator_only
from hagent_app.storage import Database
from test_providers_credits import FakeCredits, Keys, watcher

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


async def test_a_call_before_the_first_read_hides_nothing(ledger: Ledger) -> None:
    await ledger.call(DAY, f"{DAY}T08:00:00", 2.0)
    await ledger.read(f"{DAY} 09:00", 100.0)
    # Without an interval, the cost view has the whole recorded cost of the day.
    assert await ledger.days() == {DAY: (None, 2.0)}
    await ledger.read(f"{DAY} 09:15", 102.0)
    assert await ledger.days() == {DAY: (2.0, 0.0)}
    assert ledger.status()["differs"] is True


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


async def test_a_late_first_read_of_a_day_moves_both_sides(ledger: Ledger) -> None:
    await ledger.read(f"{BEFORE} 23:45", 100.0)
    await ledger.call(DAY, f"{DAY}T00:02:00", 1.25)
    await ledger.read(f"{DAY} 00:04", 101.25)
    assert ledger.status()["differs"] is False
    await ledger.read(f"{DAY} 00:15", 101.25)
    assert await ledger.days() == {BEFORE: (1.25, 1.25), DAY: (0.0, 0.0)}
    assert ledger.status()["differs"] is False


async def test_a_gap_at_midnight_counts_each_call_one_time(ledger: Ledger) -> None:
    """No read at midnight: the change goes to the new day, and so do the recorded calls
    after the last read."""
    await ledger.read(f"{BEFORE} 09:00", 100.0)
    await ledger.call(BEFORE, f"{BEFORE}T13:00:00", 1.0)
    await ledger.read(f"{BEFORE} 14:00", 101.0)
    await ledger.call(BEFORE, f"{BEFORE}T18:00:00", 5.0)
    await ledger.call(DAY, f"{DAY}T08:00:00", 2.0)
    await ledger.read(f"{DAY} 10:00", 108.0)
    assert await ledger.days() == {BEFORE: (1.0, 1.0), DAY: (7.0, 7.0)}
    assert ledger.status()["differs"] is False
    assert await ledger.times() == [
        (f"{BEFORE}T09:00:00+00:00", f"{BEFORE}T14:00:00+00:00"),
        (f"{BEFORE}T14:00:00+00:00", f"{DAY}T10:00:00+00:00"),
    ]


@pytest.mark.parametrize(
    ("used", "key"), [(3.0, KEY), (900.0, "sk-or-other")], ids=["lower", "other key"]
)
async def test_another_account_starts_a_new_count(
    ledger: Ledger, used: float, key: str
) -> None:
    await ledger.read(f"{DAY} 09:00", 100.0)
    await ledger.read(f"{DAY} 10:00", 101.0)
    # Nobody knows the provider spend from 10:00 to 11:00, so this call has no pair.
    await ledger.call(DAY, f"{DAY}T10:30:00", 9.0)
    await ledger.read(f"{DAY} 11:00", used, key)
    assert await ledger.days() == {DAY: (1.0, 0.0)}
    await ledger.call(DAY, f"{DAY}T11:30:00", 0.5)
    await ledger.read(f"{DAY} 12:00", used + 2, key)
    assert await ledger.days() == {DAY: (3.0, 0.5)}
    # The next day too.
    await ledger.read("2026-12-08 00:00:03", 500.0, "sk-or-third")
    assert await ledger.days() == {DAY: (3.0, 0.5), "2026-12-08": (None, 0.0)}


async def test_the_table_never_holds_the_key(ledger: Ledger) -> None:
    await ledger.read(f"{DAY} 09:00", 100.0)
    rows = await ledger.db.run(
        lambda c: c.execute("SELECT * FROM provider_spend").fetchall()
    )
    assert KEY not in str([tuple(r) for r in rows])


async def test_old_days_go(ledger: Ledger) -> None:
    await ledger.read(f"{DAY} 09:00", 100.0)
    ledger.now += timedelta(days=KEEP_DAYS + 1)
    await ledger.ledger.add(101.0, KEY)
    count = await ledger.db.run(
        lambda c: c.execute("SELECT COUNT(*) FROM provider_spend").fetchone()[0]
    )
    assert count == 1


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


async def test_the_setting_applies_at_once(ledger: Ledger) -> None:
    await ledger.read(f"{DAY} 00:00:01", 100.0)
    await ledger.read(f"{DAY} 12:00", 103.0)
    assert ledger.status()["differs"] is True
    for limit, differs in ((4.0, False), (2.0, True), (0.0, False)):
        ledger.limit = limit
        ledger.ledger.recheck()
        assert ledger.status()["differs"] is differs


async def test_the_off_switch_clears_the_warning_before_a_read(ledger: Ledger) -> None:
    """After an app start, HA can still show the issue of the last run."""
    ledger.limit = 0.0
    assert ledger.status()["differs"] is False
    ledger.ledger.recheck()
    assert ledger.changes == 1
    # On again, but still no read: HA changes nothing.
    ledger.limit = 1.0
    ledger.ledger.recheck()
    assert (ledger.status()["differs"], ledger.changes) == (None, 2)


async def test_the_report_has_each_provider(ledger: Ledger) -> None:
    await ledger.read(f"{DAY} 00:00:01", 100.0)
    await ledger.call(DAY, f"{DAY}T10:00:00", 1.5)
    await ledger.read(f"{DAY} 12:00", 103.0)
    await ledger.call(BEFORE, f"{BEFORE}T10:00:00", 0.25)
    await ledger.call(DAY, f"{DAY}T10:00:00", 0.5, provider="openai")
    await ledger.call("2026-11-01", "2026-11-01T10:00:00", 9.0, provider="anthropic")
    data = await ledger.ledger.report(7)
    whole = {"since": None, "until": None, "differs": False}
    assert data == {
        "since": "2026-12-01",
        "threshold_usd": 1.0,
        "providers": [
            {
                "provider": "openai",
                "compared": False,
                "days": [
                    {"day": DAY, "provider_usd": None, "recorded_usd": 0.5, **whole}
                ],
            },
            {
                "provider": "openrouter",
                "compared": True,
                "days": [
                    {
                        "day": BEFORE,
                        "provider_usd": None,
                        "recorded_usd": 0.25,
                        **whole,
                    },
                    {
                        "day": DAY,
                        "provider_usd": 3.0,
                        "recorded_usd": 1.5,
                        "since": f"{DAY}T00:00:01+00:00",
                        "until": f"{DAY}T12:00:00+00:00",
                        "differs": True,
                    },
                ],
            },
        ],
    }


# ------------------------------------------------------------- the watcher


async def test_each_good_read_goes_to_the_ledger() -> None:
    fake = FakeCredits(total=50, used=10)
    w, _ = watcher(fake)
    reads: list[tuple[float, str]] = []

    async def add(used: float, key: str) -> None:
        reads.append((used, key))

    w.on_read = add
    await w.check()
    fake.used = 11
    await w.check()
    fake.status = 500
    assert await w.check_safely() is False
    assert reads == [(10.0, KEY), (11.0, KEY)]


async def test_a_fault_of_the_ledger_keeps_the_balance(
    caplog: pytest.LogCaptureFixture,
) -> None:
    w, changes = watcher(FakeCredits(total=50, used=48))

    async def fail(_used: float, _key: str) -> None:
        raise sqlite3.OperationalError

    w.on_read = fail
    assert await w.check_safely() is True
    assert (w.error, changes) == (None, [True])
    assert "provider spend" in caplog.text


@pytest.mark.parametrize(
    ("now", "wait"),
    [
        (datetime(2026, 12, 7, 12, 0, tzinfo=UTC), 900.0),
        (datetime(2026, 12, 7, 23, 55, tzinfo=UTC), 301.0),
        (datetime(2026, 12, 7, 23, 59, 59, tzinfo=UTC), 2.0),
    ],
)
def test_the_watcher_reads_at_the_start_of_each_budget_day(
    now: datetime, wait: float
) -> None:
    w = CreditWatcher(None, "", Keys(), lambda: 5.0, clock=lambda: now)  # type: ignore[arg-type]
    assert w.wait_seconds() == pytest.approx(wait)


async def test_the_component_wires_the_ledger(providers_env: Any) -> None:
    env = await providers_env()
    component = env.component
    changes: list[dict[str, Any] | None] = []
    component.on_spend_change = lambda: changes.append(component.spend_status())
    await component.credits.on_read(10.0, KEY)
    # One read has nothing to compare.
    assert changes == []
    await component.credits.on_read(10.0, KEY)
    [status] = changes
    assert status is not None
    assert status["differs"] is False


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


async def test_without_an_openrouter_key_the_link_has_no_spend(
    providers_env: Any,
) -> None:
    env = await providers_env()
    component = env.component
    states: list[dict[str, Any] | None] = []
    component.on_spend_change = lambda: states.append(component.spend_status())
    component._keys = Keys(None)
    component._credits_on_settings(frozenset({"api_key.openrouter"}))
    assert states == [None]


def test_only_the_operator_changes_the_setting() -> None:
    assert operator_only("spend_difference_usd")


# ---------------------------------------------------------------- the link


def test_spend_state_of_the_link() -> None:
    empty = {
        "day": None,
        "provider_usd": None,
        "recorded_usd": None,
        "threshold_usd": None,
    }
    assert spend_state(None) == {"differs": False, **empty}
    found = {
        "differs": True,
        "day": DAY,
        "provider_usd": 3.0,
        "recorded_usd": 1.5,
        "threshold_usd": 1.0,
    }
    assert spend_state(found) == found
