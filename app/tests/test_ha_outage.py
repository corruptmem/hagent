"""Tests of the HA outage handling (TASK-136).

An HA outage is a time when the state cache is not current.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hagent_app.ha import state_cache
from hagent_app.ha.state_cache import OUTAGE_BOUND, OUTAGE_GRACE, StateCache
from hagent_app.tools import registry as registry_module
from hagent_app.tools.registry import HARegistry
from helpers.wait import WAIT_SECONDS, wait_until

START = datetime(2026, 12, 2, 21, 30, tzinfo=UTC)

Listener = Callable[[], Awaitable[None]]


# ------------------------------------------------------------ the fakes


class _Sub:
    async def unsubscribe(self) -> None:
        return None


class FakeClient:
    """An HA client with a connection flag and the listeners."""

    def __init__(self) -> None:
        self.connected = False
        self.connects: list[Listener] = []
        self.disconnects: list[Listener] = []
        # The next loads that fail, and the loads so far.
        self.fail = 0
        self.loads = 0

    def add_connect_listener(self, listener: Listener) -> None:
        self.connects.append(listener)

    def add_disconnect_listener(self, listener: Listener) -> None:
        self.disconnects.append(listener)

    async def subscribe_events(
        self, handler: Any, event_type: str, *, on_refused: Any = None
    ) -> Any:
        return _Sub()

    async def get_states(self) -> list[dict[str, Any]]:
        self.loads += 1
        if self.fail:
            self.fail -= 1
            raise TimeoutError
        return []

    async def command(self, _message: dict[str, Any]) -> Any:
        return await self.get_states()

    async def connect(self) -> None:
        self.connected = True
        for listener in self.connects:
            # The real client logs a listener failure and goes on.
            with contextlib.suppress(Exception):
                await listener()

    async def disconnect(self) -> None:
        self.connected = False
        for listener in self.disconnects:
            await listener()


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> datetime:
        self.now += timedelta(**delta)
        return self.now


async def _cache() -> tuple[StateCache, FakeClient, Clock]:
    client = FakeClient()
    clock = Clock()
    cache = StateCache(client, report_refresh_seconds=0, now=clock)  # type: ignore[arg-type]
    await cache.start()
    return cache, client, clock


# ------------------------------------------------------ the state cache


def _current(cache: StateCache) -> bool:
    """``cache.current``, read again each time (no type narrowing)."""
    return cache.current


async def test_the_cache_tracks_an_outage_and_its_grace_time() -> None:
    cache, client, clock = await _cache()
    # Before the first load the cache is not current.
    assert not _current(cache)
    assert cache.outage_overlaps(clock.now, clock.now)
    clock.advance(seconds=5)
    await client.connect()
    assert _current(cache)
    # The start of the app has no grace time.
    later = clock.advance(seconds=1)
    assert not cache.outage_overlaps(later, later)

    # HA restarts.
    down = clock.advance(minutes=10)
    await client.disconnect()
    assert not _current(cache)
    assert cache.outage_overlaps(down, down)
    # An invocation that started before the outage and ended in it.
    assert cache.outage_overlaps(down - timedelta(seconds=30), down)
    clock.advance(minutes=1)
    await client.connect()
    up = clock.now
    assert _current(cache)
    # The grace time after the outage counts.
    inside = up + OUTAGE_GRACE - timedelta(seconds=1)
    assert cache.outage_overlaps(inside, inside)
    # After the grace time, HA is up again: nothing counts.
    after = up + OUTAGE_GRACE + timedelta(seconds=1)
    assert not cache.outage_overlaps(after, after)
    # An interval before the outage does not count either.
    before = down - timedelta(minutes=5)
    assert not cache.outage_overlaps(before, before + timedelta(seconds=10))


async def test_wait_current_returns_at_the_end_of_the_outage() -> None:
    cache, client, _ = await _cache()
    await client.connect()
    await client.disconnect()
    waiter = asyncio.create_task(cache.wait_current())
    await asyncio.sleep(0.01)
    assert not waiter.done()
    await client.connect()
    await asyncio.wait_for(waiter, WAIT_SECONDS)
    # A current cache does not wait.
    await asyncio.wait_for(cache.wait_current(), WAIT_SECONDS)


# ------------------------------------------- retry, bound and registry


@pytest.fixture
def fast_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(state_cache, "RETRY_FIRST_SECONDS", 0.01)
    monkeypatch.setattr(state_cache, "RETRY_MAX_SECONDS", 0.02)
    monkeypatch.setattr(registry_module, "RETRY_FIRST_SECONDS", 0.01)
    monkeypatch.setattr(registry_module, "RETRY_MAX_SECONDS", 0.02)


def _masking(cache: StateCache) -> bool:
    return cache.masking


@pytest.mark.usefixtures("fast_retry")
async def test_a_failed_load_while_connected_retries_and_ends_the_outage() -> None:
    """S1: HA is busy after its start and the load times out. The cache
    loads again while the client is connected, and the outage ends."""
    cache, client, _ = await _cache()
    try:
        client.fail = 2
        await client.connect()
        assert not _current(cache)
        await asyncio.wait_for(cache.wait_current(), WAIT_SECONDS)
        assert _current(cache)
        assert client.loads == 3
    finally:
        await cache.stop()


@pytest.mark.usefixtures("fast_retry")
async def test_a_stuck_load_expires_the_episode_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """S1: a load that keeps failing hides failures for at most
    OUTAGE_BOUND. Then one WARNING, no masking and no wait."""
    cache, client, clock = await _cache()
    try:
        await client.connect()
        clock.advance(minutes=10)
        client.fail = 1_000_000
        await client.disconnect()
        await client.connect()
        assert not _current(cache)
        clock.advance(minutes=14)
        assert _masking(cache)
        assert cache.outage_overlaps(clock.now, clock.now)
        waiter = asyncio.create_task(cache.wait_current())
        await asyncio.sleep(0.05)
        assert not waiter.done()

        clock.advance(minutes=2)
        with caplog.at_level(logging.WARNING, logger=state_cache.__name__):
            assert not _masking(cache)
            assert not cache.outage_overlaps(clock.now, clock.now)
            assert not cache.masking
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len([r for r in warnings if "not current for" in r.message]) == 1
        # The waiting invocations run now.
        await asyncio.wait_for(waiter, WAIT_SECONDS)
        await asyncio.wait_for(cache.wait_current(), WAIT_SECONDS)

        # HA loads again. After the grace time the episode ends, and the
        # next outage hides failures again.
        client.fail = 0
        await client.disconnect()
        await client.connect()
        assert _current(cache)
        clock.advance(minutes=3)
        assert _masking(cache)
        await client.disconnect()
        assert cache.outage_overlaps(clock.now, clock.now)
    finally:
        await cache.stop()


async def test_a_flapping_connection_expires_the_episode() -> None:
    """S3: outages that start in the grace time of the last one form one
    episode. It expires after OUTAGE_BOUND."""
    cache, client, clock = await _cache()
    await client.connect()
    clock.advance(minutes=10)
    for _ in range(12):
        await client.disconnect()
        clock.advance(seconds=30)
        await client.connect()
        clock.advance(seconds=60)
    assert clock.now - START > OUTAGE_BOUND
    assert not _masking(cache)
    assert not cache.outage_overlaps(clock.now, clock.now)
    # HA is stable again: after the grace time the episode ends.
    clock.advance(minutes=3)
    assert _masking(cache)


async def test_a_single_long_disconnect_does_not_expire() -> None:
    """A plain disconnect (an HA update or restore) hides failures for its
    whole length: every failure in it has the outage as its cause."""
    cache, client, clock = await _cache()
    try:
        await client.connect()
        clock.advance(minutes=10)
        await client.disconnect()
        clock.advance(minutes=40)
        assert _masking(cache)
        assert cache.outage_overlaps(clock.now, clock.now)
        await client.connect()
        assert _current(cache)
        clock.advance(minutes=1)
        assert cache.outage_overlaps(clock.now, clock.now)
    finally:
        await cache.stop()


class FakeRegistry:
    """The registry part of the outage view."""

    def __init__(self) -> None:
        self.synced = False
        self.load_failed = False
        self.listeners: list[Callable[[Any], Awaitable[None]]] = []

    def add_reload_listener(self, listener: Callable[[Any], Awaitable[None]]) -> None:
        self.listeners.append(listener)

    async def loaded(self) -> None:
        self.synced = True
        for listener in self.listeners:
            await listener(object())


async def test_the_outage_ends_only_when_the_registry_loaded_too() -> None:
    """S4: after a connect, the outage lasts until the state cache and the
    registry are both current, in either order."""
    cache, client, clock = await _cache()
    registry = FakeRegistry()
    cache.attach_registry(registry)
    await client.connect()
    assert not _current(cache)
    await registry.loaded()
    assert _current(cache)
    # The start of the app has no grace time.
    later = clock.advance(seconds=1)
    assert not cache.outage_overlaps(later, later)

    # HA restarts.
    clock.advance(minutes=10)
    # The registry loads first, then the states.
    await client.disconnect()
    registry.synced = False
    await registry.loaded()
    assert not _current(cache)
    await client.connect()
    assert _current(cache)
    # The states load first, and the registry is late.
    clock.advance(minutes=10)
    await client.disconnect()
    registry.synced = False
    await client.connect()
    assert not _current(cache)
    late = clock.advance(minutes=3)
    assert cache.outage_overlaps(late, late)
    await registry.loaded()
    assert _current(cache)
    assert cache.last_recovery() == late + OUTAGE_GRACE


@pytest.mark.usefixtures("fast_retry")
async def test_a_failed_registry_load_retries_while_connected() -> None:
    """S4: the registry loads again after a failed load."""
    client = FakeClient()
    client.connected = True
    client.fail = 2
    registry = HARegistry(client)  # type: ignore[arg-type]
    await registry.start()
    try:
        await asyncio.wait_for(registry.wait_loaded(), WAIT_SECONDS)
        assert registry.synced
        # A registry event while HA is up keeps ``synced``.
        registry._on_event({})
        assert registry.synced
        await asyncio.wait_for(registry.wait_loaded(), WAIT_SECONDS)
        await client.disconnect()
        assert not registry.synced
    finally:
        await registry.stop()


async def test_a_long_disconnect_with_a_late_registry_keeps_masking() -> None:
    """Re-review B1: after a 40 min disconnect the registry loads a few
    seconds after the states. The normal load is not a stuck load."""
    cache, client, clock = await _cache()
    registry = FakeRegistry()
    try:
        cache.attach_registry(registry)
        await client.connect()
        await registry.loaded()
        clock.advance(minutes=10)
        registry.synced = False
        await client.disconnect()
        clock.advance(minutes=40)
        await client.connect()
        clock.advance(seconds=5)
        assert not _current(cache)
        assert _masking(cache)
        assert cache.outage_overlaps(clock.now, clock.now)
        await registry.loaded()
        assert _current(cache)
        clock.advance(minutes=1)
        assert _masking(cache)
        assert cache.outage_overlaps(clock.now, clock.now)
    finally:
        await cache.stop()


async def test_a_failing_registry_load_expires_after_the_bound() -> None:
    """A registry load that keeps failing while HA is connected is a stuck
    load: it expires OUTAGE_BOUND after the first failure."""
    cache, client, clock = await _cache()
    registry = FakeRegistry()
    try:
        cache.attach_registry(registry)
        await client.connect()
        await registry.loaded()
        registry.synced = False
        await client.disconnect()
        clock.advance(minutes=30)
        await client.connect()
        registry.load_failed = True
        assert _masking(cache)  # the first failure starts the clock
        clock.advance(minutes=14)
        assert _masking(cache)
        clock.advance(minutes=2)
        assert not _masking(cache)
    finally:
        await cache.stop()


@pytest.mark.usefixtures("fast_retry")
async def test_a_stuck_first_load_at_app_start_expires() -> None:
    """Re-review S7: the outage at app start has a bound too when the
    first load keeps failing while the client is connected."""
    cache, client, clock = await _cache()
    try:
        client.fail = 1_000_000
        await client.connect()
        # The load at the connect failed, and a retry too.
        await wait_until(lambda: client.loads >= 2)
        assert _masking(cache)
        clock.advance(minutes=16)
        assert not _masking(cache)
    finally:
        await cache.stop()


class GateClient(FakeClient):
    """A client whose state load and registry commands can block, and
    whose registry commands can fail."""

    def __init__(self) -> None:
        super().__init__()
        self.state_gate: asyncio.Event | None = None
        self.gated = False
        self.cmd_fail = 0

    async def get_states(self) -> list[dict[str, Any]]:
        if self.state_gate is not None:
            self.gated = True
            await self.state_gate.wait()
        return await super().get_states()

    async def command(self, _message: dict[str, Any]) -> Any:
        if self.cmd_fail:
            self.cmd_fail -= 1
            raise TimeoutError
        return []


def _load_failed(registry: registry_module.HARegistry) -> bool:
    return registry.load_failed


async def test_an_old_registry_failure_is_not_a_stuck_load_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Second re-review S8, with the real registry registered after the
    cache (as in the app): a registry failure before a disconnect does not
    start the stuck-load clock during the normal load after the connect."""
    monkeypatch.setattr(registry_module, "RETRY_FIRST_SECONDS", 0.01)
    monkeypatch.setattr(registry_module, "RETRY_MAX_SECONDS", 0.02)
    client = GateClient()
    clock = Clock()
    cache = StateCache(client, report_refresh_seconds=0, now=clock)  # type: ignore[arg-type]
    await cache.start()
    registry = registry_module.HARegistry(client)  # type: ignore[arg-type]
    await registry.start()
    cache.attach_registry(registry)
    try:
        await client.connect()
        await asyncio.wait_for(registry.wait_loaded(), WAIT_SECONDS)
        assert cache.current
        client.cmd_fail = 1_000
        registry._on_event({})
        await wait_until(lambda: _load_failed(registry))
        await client.disconnect()
        assert not _load_failed(registry)
        clock.advance(minutes=40)
        client.cmd_fail = 0
        client.state_gate = asyncio.Event()
        connecting = asyncio.create_task(client.connect())
        await wait_until(lambda: client.gated)
        assert cache.masking
        client.state_gate.set()
        await connecting
        await asyncio.wait_for(registry.wait_loaded(), WAIT_SECONDS)
        clock.advance(minutes=20)
        await client.disconnect()
        await client.connect()
        assert cache.masking
    finally:
        await registry.stop()
        await cache.stop()
