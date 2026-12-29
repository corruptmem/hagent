import asyncio
import contextlib
import logging
import threading
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.config import Config, ConfigError
from hagent_app.ha import HAClient, StateCache, state_cache
from hagent_app.ha.client import HAError
from hagent_app.ha.state_cache import State, StatesConfig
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


async def test_initial_load(cache: StateCache) -> None:
    assert len(cache) == 2
    light = cache.get("light.one")
    assert light is not None
    assert light.state == "off"
    assert light.attributes["brightness"] == 0
    assert "sensor.two" in cache
    assert cache.get("sensor.absent") is None
    assert not cache.stale


async def test_updates_adds_and_removes(fake_ha: FakeHA, cache: StateCache) -> None:
    await fake_ha.set_state("light.one", "on", {"brightness": 200})
    await fake_ha.set_state("switch.new", "on")
    await fake_ha.remove_state("sensor.two")
    await wait_until(lambda: "sensor.two" not in cache and "switch.new" in cache)
    light = cache.get("light.one")
    assert light is not None
    assert light.state == "on"
    assert light.attributes["brightness"] == 200


async def test_service_call_updates_cache(fake_ha: FakeHA, cache: StateCache) -> None:
    ha = cache._client
    await ha.call_service("light", "turn_on", target={"entity_id": "light.one"})
    state = cache.get("light.one")
    # The event arrives before the result, so the cache is current already.
    assert state is not None
    assert state.state == "on"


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


def _event(
    entity_id: str, new: dict[str, Any] | None, fired: datetime
) -> dict[str, Any]:
    return {
        "event_type": "state_changed",
        "time_fired": fired.isoformat(),
        "data": {"entity_id": entity_id, "old_state": None, "new_state": new},
        "context": make_context(),
    }


def _state(entity_id: str, value: str, at: datetime) -> dict[str, Any]:
    return {
        "entity_id": entity_id,
        "state": value,
        "attributes": {},
        "last_changed": at.isoformat(),
        "last_updated": at.isoformat(),
        "context": make_context(),
    }


async def test_events_held_during_load_merge_by_time(fake_ha: FakeHA) -> None:
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    old, snap, new = t0, t0 + timedelta(seconds=1), t0 + timedelta(seconds=2)
    fake_ha.states = {
        "a.x": _state("a.x", "snapshot", snap),
        "b.x": _state("b.x", "snapshot", snap),
        "c.x": _state("c.x", "snapshot", snap),
    }
    client = HAClient(fake_ha.url, fake_ha.token, **FAST)
    cache = StateCache(client)
    await cache.start()

    async def get_states_with_race(ha: FakeHA, _msg: dict[str, Any]) -> list[Any]:
        snapshot = list(ha.states.values())
        # These events reach the client after the subscribe and before the
        # get_states result, so the cache holds them during the load.
        await ha._broadcast(_event("a.x", _state("a.x", "older", old), old))
        await ha._broadcast(_event("b.x", _state("b.x", "newer", new), new))
        await ha._broadcast(_event("c.x", None, new))
        await ha._broadcast(_event("d.x", _state("d.x", "created", new), new))
        return snapshot

    fake_ha.handlers["get_states"] = get_states_with_race
    await client.start()
    try:
        await asyncio.wait_for(cache.wait_ready(), WAIT_SECONDS)
        a, b, d = cache.get("a.x"), cache.get("b.x"), cache.get("d.x")
        assert a is not None
        assert a.state == "snapshot"  # The older event is skipped.
        assert b is not None
        assert b.state == "newer"
        assert "c.x" not in cache
        assert d is not None
        assert d.state == "created"
    finally:
        await cache.stop()
        await client.stop()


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


async def test_the_load_reads_last_reported(timed: StateCache) -> None:
    assert _times(timed, "sensor.t") == ("21.5", T0, T0 + timedelta(seconds=10))
    # A state without last_reported uses last_updated.
    assert _times(timed, "sensor.old") == ("1", T0, T0)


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


async def test_a_state_changed_event_sets_all_times_and_an_old_one_is_skipped(
    fake_ha: FakeHA, timed: StateCache
) -> None:
    t1 = T0 + timedelta(seconds=60)
    await fake_ha._broadcast(
        _event("sensor.t", _reported("sensor.t", "22", t1, t1), t1)
    )
    await wait_until(lambda: _times(timed, "sensor.t")[0] == "22")
    assert _times(timed, "sensor.t") == ("22", t1, t1)
    # The same update again with an older report keeps the later report.
    timed.report_event(_report_event("sensor.t", t1, t1 + timedelta(seconds=5)))
    await fake_ha._broadcast(
        _event("sensor.t", _reported("sensor.t", "22", t1, t1), t1)
    )
    await fake_ha._broadcast(_event("sensor.t", _state("sensor.t", "old", T0), T0))
    await asyncio.sleep(0.05)
    assert _times(timed, "sensor.t") == ("22", t1, t1 + timedelta(seconds=5))


async def test_reports_held_during_a_load_merge_by_time(fake_ha: FakeHA) -> None:
    snap_reported = T0 + timedelta(seconds=10)
    fake_ha.states = {
        "a.x": _reported("a.x", "v", T0, snap_reported),
        "b.x": _reported("b.x", "v", T0, snap_reported),
    }
    client = HAClient(fake_ha.url, fake_ha.token, **FAST)
    cache = StateCache(client, report_refresh_seconds=0)
    await cache.start()

    async def get_states_with_race(ha: FakeHA, _msg: dict[str, Any]) -> list[Any]:
        snapshot = [dict(s) for s in ha.states.values()]
        # Reports that arrive during the load: one newer, one older than the
        # snapshot.
        cache.report_event(_report_event("a.x", T0, T0 + timedelta(seconds=20)))
        cache.report_event(_report_event("b.x", T0, T0 + timedelta(seconds=5)))
        return snapshot

    fake_ha.handlers["get_states"] = get_states_with_race
    await client.start()
    try:
        await asyncio.wait_for(cache.wait_ready(), WAIT_SECONDS)
        assert _times(cache, "a.x")[2] == T0 + timedelta(seconds=20)
        assert _times(cache, "b.x")[2] == snap_reported
    finally:
        await cache.stop()
        await client.stop()


async def test_the_cache_never_subscribes_to_state_reported(
    fake_ha: FakeHA, timed: StateCache
) -> None:
    kinds = [c.get("event_type") for c in fake_ha.commands_of("subscribe_events")]
    assert kinds == ["state_changed"]
    # Like HA Core, the fake refuses the subscription.
    with pytest.raises(HAError, match="Event filter is required"):
        await timed._client.command(
            {"type": "subscribe_events", "event_type": "state_reported"}
        )


async def test_the_refresh_moves_only_last_reported(
    fake_ha: FakeHA, timed: StateCache
) -> None:
    later = T0 + timedelta(seconds=90)
    fake_ha.states["sensor.t"]["last_reported"] = later.isoformat()
    # An entity with a newer update in HA: the state_changed event decides.
    fake_ha.states["sensor.old"] = _reported(
        "sensor.old", "2", T0 + timedelta(seconds=1), later
    )
    before = len(fake_ha.commands)
    await timed.refresh_reported()
    assert _times(timed, "sensor.t") == ("21.5", T0, later)
    assert _times(timed, "sensor.old") == ("1", T0, T0)
    assert [c["type"] for c in fake_ha.commands[before:]] == ["get_states"]


async def test_the_refresh_runs_on_its_interval(fake_ha: FakeHA) -> None:
    fake_ha.set_state("sensor.t", "21.5")
    client = HAClient(fake_ha.url, fake_ha.token, **FAST)
    cache = StateCache(client, report_refresh_seconds=0.05)
    await cache.start()
    await client.start()
    try:
        await asyncio.wait_for(cache.wait_ready(), WAIT_SECONDS)
        first = cache.get("sensor.t")
        assert first is not None
        await asyncio.sleep(0.01)
        # The same value again: HA moves only last_reported and sends no
        # state_changed event.
        await fake_ha.set_state("sensor.t", "21.5")
        await wait_until(lambda: _times(cache, "sensor.t")[2] > first.last_reported)
        state = cache.get("sensor.t")
        assert state is not None
        assert state.last_updated == first.last_updated
        assert state.last_changed == first.last_changed
    finally:
        await cache.stop()
        await client.stop()


# --------------------------------------------- the refresh option (review)


def test_the_refresh_option_default_is_five_minutes() -> None:
    assert StatesConfig().report_refresh_seconds == 300
    assert StatesConfig(0).report_refresh_seconds == 0
    assert StatesConfig(10).report_refresh_seconds == 10


@pytest.mark.parametrize(
    "value", ["60", True, False, None, 0.01, 9.9, -1, float("nan"), float("inf")]
)
def test_the_refresh_option_refuses_bad_values(value: Any) -> None:
    with pytest.raises(ConfigError, match="report_refresh_seconds"):
        StatesConfig(value)


def test_a_bad_refresh_option_is_a_config_error_at_section() -> None:
    config = Config(
        ha_url="ws://unused.invalid/api/websocket",
        ha_token="unused",  # noqa: S106 - not a secret
        data_dir=Path("/unused"),
        options={"states": {"report_refresh_seconds": "fast"}},
    )
    with pytest.raises(ConfigError, match="report_refresh_seconds"):
        config.section("states", StatesConfig)


class _FailingClient:
    connected = True

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0

    async def get_states(self) -> list[dict[str, Any]]:
        self.calls += 1
        if self.calls <= self.failures:
            msg = "HA is busy"
            raise HAError(msg)
        return []


async def test_refresh_failures_log_a_warning_then_rate_limit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _FailingClient(failures=9)
    cache = StateCache(client, report_refresh_seconds=0)  # type: ignore[arg-type]
    cache._synced = True
    cache._refresh_seconds = 0.001
    caplog.set_level(logging.INFO, logger="hagent_app.ha.state_cache")
    task = asyncio.create_task(cache._refresh_loop())
    try:
        await wait_until(lambda: client.calls >= 11)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    records = [r for r in caplog.records if "refresh" in r.getMessage()]
    warnings = [r.getMessage() for r in records if r.levelno == logging.WARNING]
    # Failures 1, 2, 4 and 8 of 9 are logged.
    assert len(warnings) == 4
    assert warnings[0] == "last_reported refresh failed: HA is busy"
    assert "failed 8 times" in warnings[-1]
    recovered = [r.getMessage() for r in records if r.levelno == logging.INFO]
    assert recovered == ["last_reported refresh works again after 9 failures"]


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

    def held(raw: list[dict[str, Any]]) -> dict[str, State]:
        threads.append(threading.get_ident())
        entered.set()
        assert go.wait(WAIT_SECONDS)
        return parse(raw)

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
