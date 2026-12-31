import asyncio
import threading
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hagent_app.ha import HAClient, StateCache, state_cache
from hagent_app.ha.state_cache import ReportedTimes, State
from hagent_app.tools.registry import HARegistry
from helpers.fake_ha import FakeCommandError, FakeHA, make_context
from helpers.wait import WAIT_SECONDS, wait_until

FAST = {"backoff_initial": 0.01, "backoff_max": 0.05, "timeout": 2.0}


@pytest.fixture
async def cache(fake_ha: FakeHA) -> AsyncIterator[StateCache]:
    fake_ha.set_state("light.one", "off", {"brightness": 0})
    fake_ha.set_state("sensor.two", "21.5")
    client = HAClient(fake_ha.url, fake_ha.token, **FAST)
    states = StateCache(client)
    await states.start()
    await client.start()
    await asyncio.wait_for(states.wait_ready(), WAIT_SECONDS)
    yield states
    await states.stop()
    await client.stop()


async def test_keeps_data_while_ha_restarts_then_reloads(
    fake_ha: FakeHA, cache: StateCache
) -> None:
    await fake_ha.restart()
    await wait_until(lambda: cache.stale)
    light = cache.get("light.one")
    assert light is not None  # Still readable during the restart.
    assert light.state == "off"
    # HA changes while the app has no connection.
    fake_ha.states["light.one"]["state"] = "on"
    fake_ha.states["light.one"]["last_updated"] = datetime.now(UTC).isoformat()
    del fake_ha.states["sensor.two"]
    fake_ha.up()
    await wait_until(lambda: not cache.stale)
    light = cache.get("light.one")
    assert light is not None
    assert light.state == "on"
    assert "sensor.two" not in cache
    assert len(fake_ha.commands_of("get_states")) == 2


def _state(entity_id: str, value: str, at: datetime) -> dict[str, Any]:
    return {
        "entity_id": entity_id,
        "state": value,
        "attributes": {},
        "last_changed": at.isoformat(),
        "last_updated": at.isoformat(),
        "context": make_context(),
    }


async def test_failed_reload_leaves_cache_stale(fake_ha: FakeHA) -> None:
    fake_ha.set_state("light.one", "off")
    client = HAClient(fake_ha.url, fake_ha.token, **FAST)
    cache = StateCache(client)
    await cache.start()

    def fail(_ha: FakeHA, _msg: dict[str, Any]) -> None:
        raise FakeCommandError("unknown_error", "HA is still starting")

    fake_ha.handlers["get_states"] = fail
    await client.start()
    try:
        await asyncio.wait_for(client.wait_connected(), WAIT_SECONDS)
        await wait_until(lambda: bool(fake_ha.commands_of("get_states")))
        await asyncio.sleep(0.05)
        assert client.connected
        assert cache.stale
        assert not cache.ready
        del fake_ha.handlers["get_states"]
        await fake_ha.restart()
        fake_ha.up()
        await asyncio.wait_for(cache.wait_ready(), WAIT_SECONDS)
        assert not cache.stale
    finally:
        await cache.stop()
        await client.stop()


# ------------------------------------------------- last_reported (task-41)


def _reported(entity_id: str, value: str, updated: datetime, reported: datetime) -> Any:
    state = _state(entity_id, value, updated)
    state["last_reported"] = reported.isoformat()
    return state


def _report_event(entity_id: str, updated: datetime, reported: datetime) -> Any:
    """A ``state_reported`` event as HA builds it."""
    return {
        "event_type": "state_reported",
        "time_fired": reported.isoformat(),
        "data": {
            "entity_id": entity_id,
            "last_reported": reported.isoformat(),
            "old_last_reported": updated.isoformat(),
            "new_state": _reported(entity_id, "21.5", updated, reported),
        },
        "context": make_context(),
    }


T0 = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
async def timed(fake_ha: FakeHA) -> AsyncIterator[StateCache]:
    """A cache with one sensor (updated T0, reported T0+10s) and no refresh."""
    fake_ha.states = {
        "sensor.t": _reported("sensor.t", "21.5", T0, T0 + timedelta(seconds=10)),
        "sensor.old": _state("sensor.old", "1", T0),  # HA before 2024.3
    }
    client = HAClient(fake_ha.url, fake_ha.token, **FAST)
    cache = StateCache(client, report_refresh_seconds=0)
    await cache.start()
    await client.start()
    await asyncio.wait_for(cache.wait_ready(), WAIT_SECONDS)
    yield cache
    await cache.stop()
    await client.stop()


def _times(cache: StateCache, entity_id: str) -> tuple[str, datetime, datetime]:
    state = cache.get(entity_id)
    assert state is not None
    return state.state, state.last_updated, state.last_reported


async def test_a_report_moves_only_last_reported_and_never_back(
    timed: StateCache,
) -> None:
    before = timed.get("sensor.t")
    timed.report_event(_report_event("sensor.t", T0, T0 + timedelta(seconds=20)))
    after = timed.get("sensor.t")
    assert after is not None
    assert before is not None
    assert after.last_reported == T0 + timedelta(seconds=20)
    assert (after.state, after.attributes, after.last_changed, after.last_updated) == (
        before.state,
        before.attributes,
        before.last_changed,
        before.last_updated,
    )
    # An older report never moves it back.
    timed.report_event(_report_event("sensor.t", T0, T0 + timedelta(seconds=15)))
    assert _times(timed, "sensor.t")[2] == T0 + timedelta(seconds=20)
    # A report of another update (other last_updated) is not for this state.
    other = T0 - timedelta(seconds=5)
    timed.report_event(_report_event("sensor.t", other, T0 + timedelta(seconds=30)))
    assert _times(timed, "sensor.t")[2] == T0 + timedelta(seconds=20)
    # A report for an unknown entity adds nothing.
    timed.report_event(_report_event("sensor.none", T0, T0))
    assert "sensor.none" not in timed
    # A bad report is ignored.
    timed.report_event({"data": {"entity_id": "sensor.t", "new_state": {}}})
    assert _times(timed, "sensor.t")[2] == T0 + timedelta(seconds=20)


async def test_the_true_times_of_the_source(fake_ha: FakeHA, timed: StateCache) -> None:
    """TASK-303: ``get_states`` keeps the old time of a steady entity."""
    t = T0.timestamp()
    answers = [
        # The change of sensor.old is not here yet: the next question is the same.
        ReportedTimes(t + 60, [["sensor.t", t, t + 50], ["sensor.old", t + 5, t + 55]]),
        # An older time, bad rows and an unknown entity.
        ReportedTimes(t + 90, [["sensor.t", t, t + 40], ["sensor.t", "x"], [1, 2, 3]]),
        None,
        None,
    ]
    asked: list[float | None] = []

    async def source(since: float | None) -> ReportedTimes | None:
        asked.append(since)
        return answers.pop(0)

    timed.reported_source = source
    loads = len(fake_ha.commands_of("get_states"))
    late = T0 + timedelta(seconds=50)
    await timed.refresh_reported()
    assert _times(timed, "sensor.t") == ("21.5", T0, late)
    assert _times(timed, "sensor.old") == ("1", T0, T0)
    await timed.refresh_reported()
    assert _times(timed, "sensor.t")[2] == late
    assert len(fake_ha.commands_of("get_states")) == loads
    # No answer: the refresh reads the times of ``get_states``.
    await timed.refresh_reported()
    assert asked == [None, None, t + 90]
    assert len(fake_ha.commands_of("get_states")) == loads + 1
    # A new load of the states does not move the time back, and starts again.
    await fake_ha.restart()
    await wait_until(lambda: timed.stale)
    fake_ha.up()
    await wait_until(lambda: not timed.stale)
    assert _times(timed, "sensor.t")[2] == late
    await timed.refresh_reported()
    assert asked[-1] is None


# --------------------------------------------- the refresh option (review)


# --------------------------------------- a refused subscription (TASK-210.31)


def _refuse(event_type: str, fake_ha: FakeHA) -> None:
    def handler(_ha: FakeHA, msg: dict[str, Any]) -> None:
        if msg.get("event_type") == event_type:
            raise FakeCommandError("unauthorized", "Unauthorized")

    fake_ha.handlers["subscribe_events"] = handler


async def test_a_cache_with_no_subscription_is_stale_until_ha_accepts_it(
    fake_ha: FakeHA,
    cache: StateCache,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The states load, but no change arrives: the cache must not say that it
    is current."""
    monkeypatch.setattr("hagent_app.ha.state_cache.RETRY_FIRST_SECONDS", 0.05)
    _refuse("state_changed", fake_ha)
    await fake_ha.restart()
    fake_ha.up()
    await wait_until(lambda: cache._client.connect_count == 2)
    await wait_until(lambda: len(fake_ha.commands_of("subscribe_events")) >= 4)
    assert cache._client.connected
    assert cache.stale
    assert "the state cache gets no state changes from HA" in caplog.text
    del fake_ha.handlers["subscribe_events"]
    await wait_until(lambda: not cache.stale)
    await fake_ha.set_state("light.one", "on")
    await wait_until(lambda: cache.get("light.one").state == "on")  # type: ignore[union-attr]
    assert fake_ha.connections_accepted == 2


async def test_a_registry_with_a_refused_subscription_is_stale(
    fake_ha: FakeHA, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The scope checks use the registry, so it must not be wrong in
    silence."""
    monkeypatch.setattr("hagent_app.tools.registry.RETRY_FIRST_SECONDS", 0.05)
    client = HAClient(fake_ha.url, fake_ha.token, **FAST)
    registry = HARegistry(client)
    await registry.start()
    await client.start()
    try:
        await wait_until(lambda: not registry.stale)
        _refuse("area_registry_updated", fake_ha)
        await fake_ha.restart()
        fake_ha.up()
        await wait_until(lambda: client.connect_count == 2 and registry.load_failed)
        assert client.connected
        assert registry.stale
        assert not registry.synced
        assert "no area_registry_updated events from HA" in caplog.text
        del fake_ha.handlers["subscribe_events"]
        await wait_until(lambda: not registry.stale)
        count = registry.reload_count
        await fake_ha.registry_updated("area")
        await wait_until(lambda: registry.reload_count > count)
        assert fake_ha.connections_accepted == 2
    finally:
        await registry.stop()
        await client.stop()


async def test_the_load_parses_off_the_loop_and_keeps_the_changes_of_that_time(
    fake_ha: FakeHA, cache: StateCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-188: the parse of all states runs in a thread. A change that comes
    during the parse must win over the older state of the load."""
    parse = state_cache._parse_states
    threads: list[int] = []
    entered, go = threading.Event(), threading.Event()

    def held(raw: list[dict[str, Any]], old: Any) -> dict[str, State]:
        threads.append(threading.get_ident())
        entered.set()
        assert go.wait(WAIT_SECONDS)
        return parse(raw, old)

    monkeypatch.setattr(state_cache, "_parse_states", held)
    load = asyncio.create_task(cache._reload())
    assert await asyncio.to_thread(entered.wait, WAIT_SECONDS)
    await fake_ha.set_state("light.one", "on")
    await wait_until(lambda: bool(cache._held))
    go.set()
    await load
    assert threads != [threading.get_ident()]
    light = cache.get("light.one")
    assert light is not None
    assert light.state == "on"
