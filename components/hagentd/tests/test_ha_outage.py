"""Tests of the HA outage handling (TASK-136).

An HA outage is a time when the state cache is not current.
"""

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from hagent_app.ha.state_cache import OUTAGE_GRACE, StateCache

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
        self, handler: Any, event_type: str, **_callbacks: Any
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


# ------------------------------------------- retry, bound and registry


def _masking(cache: StateCache) -> bool:
    return cache.masking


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
