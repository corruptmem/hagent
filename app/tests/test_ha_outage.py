"""Tests of the HA outage handling (TASK-136).

An HA outage is a time when the state cache is not current. A handler
failure in an outage or in its grace time is not an agent error: it does
not wake a code agent, it does not count toward a repair issue or a
rollback rate, and it starts no paid fallback turn. Code agent invocations
of events, schedules and inputs wait for HA (bounded).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.app import AppContext
from hagent_app.code.records import CodeRecord
from hagent_app.code.waker import failure_of
from hagent_app.config import Config
from hagent_app.ha import state_cache
from hagent_app.ha.state_cache import OUTAGE_BOUND, OUTAGE_GRACE, StateCache
from hagent_app.outputs.staleness import StaleOutput
from hagent_app.pipeline import rollback
from hagent_app.pipeline.stage import HandlerStep, RuleOutcome, RuleRequest
from hagent_app.router import InvocationRequest
from hagent_app.router import outage as router_outage
from hagent_app.storage import Database
from hagent_app.tools import registry as registry_module
from hagent_app.tools.registry import HARegistry
from helpers.code import Rig, make_rig
from helpers.router import make_router
from helpers.runtime import seed_runtime
from helpers.tools import harness
from helpers.wait import WAIT_SECONDS, wait_until
from test_code_wakes import Env, _make_env
from test_router import FakeTurns, context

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


class FakeOutage:
    """An HA outage view that a test controls."""

    def __init__(self, *, down: bool = False, window: bool = False) -> None:
        self.down = down
        self.window = window
        self.masking = True
        # The invocations that wait for HA now.
        self.waiting = 0
        self._up = asyncio.Event()

    @property
    def current(self) -> bool:
        return not self.down

    def last_recovery(self) -> datetime | None:
        return None

    async def wait_current(self) -> None:
        self.waiting += 1
        try:
            while self.down:
                self._up.clear()
                await self._up.wait()
        finally:
            self.waiting -= 1

    def outage_overlaps(self, start: datetime, end: datetime) -> bool:
        return self.masking and (self.down or self.window)

    def end(self) -> None:
        self.down = False
        self._up.set()


async def _cache() -> tuple[StateCache, FakeClient, Clock]:
    client = FakeClient()
    clock = Clock()
    cache = StateCache(client, report_refresh_seconds=0, now=clock)  # type: ignore[arg-type]
    await cache.start()
    return cache, client, clock


def code(text: str) -> str:
    return text.strip() + "\n"


FAILING = code("""
def handle(inv):
    if inv["data"].get("fail"):
        raise ValueError("bad input")
    return {"log": "ok"}
""")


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


# ------------------------------------------------------ the code runtime


@pytest.fixture
async def outage_rig(tmp_path: Path) -> AsyncIterator[tuple[Rig, FakeOutage]]:
    outage = FakeOutage()
    built = await make_rig(tmp_path, outages=lambda: outage)
    yield built, outage
    await built.runtime.close()
    await built.db.close()


async def test_a_failure_during_an_outage_gets_the_outage_code(
    outage_rig: tuple[Rig, FakeOutage],
) -> None:
    rig, outage = outage_rig
    agent = await rig.add_agent()
    rig.handler(agent, FAILING)
    outage.window = True
    outcome = await rig.invoke(agent, "a", data={"fail": True})
    assert not outcome.ok
    assert outcome.reason == "ha_unavailable"
    record = outcome.record
    assert (record.status, record.failure) == ("failed", "ha_unavailable")
    # The record keeps the fingerprint and the error for the operator.
    assert record.fingerprint == "exception:ValueError:agent/__init__.py:handle"
    assert "bad input" in (record.error or "")
    # No wake reason.
    assert failure_of(record) is None
    # A good invocation in the outage stays ok.
    assert (await rig.invoke(agent, "b")).ok


async def test_a_handler_bug_while_ha_is_up_counts_as_before(
    outage_rig: tuple[Rig, FakeOutage],
) -> None:
    rig, _ = outage_rig
    agent = await rig.add_agent()
    rig.handler(agent, FAILING)
    outcome = await rig.invoke(agent, "a", data={"fail": True})
    assert outcome.reason == "code_failed"
    assert outcome.record.failure == "exception"
    found = failure_of(outcome.record)
    assert found is not None and found.kind == "error"


async def test_an_invalid_result_during_an_outage_gets_the_outage_code(
    outage_rig: tuple[Rig, FakeOutage],
) -> None:
    rig, outage = outage_rig
    agent = await rig.add_agent()
    rig.handler(agent, code("def handle(inv):\n    return {'nope': 1}"))
    outage.window = True
    outcome = await rig.invoke(agent)
    assert outcome.reason == "ha_unavailable"
    assert (outcome.record.status, outcome.record.failure) == (
        "failed",
        "ha_unavailable",
    )
    assert failure_of(outcome.record) is None


# --------------------------------------------------------- the router


def _router_ctx(rig: Rig, outage: FakeOutage) -> AppContext:
    config = Config(ha_url="http://127.0.0.1:1", ha_token="t", data_dir=rig.base)  # noqa: S106
    return AppContext(config, rig.db, None, outage, "test")  # type: ignore[arg-type]


async def _count(rig: Rig) -> int:
    row = await rig.db.run(
        lambda c: c.execute("SELECT count(*) FROM code_invocations").fetchone()
    )
    return int(row[0])


async def test_an_event_waits_for_ha_and_ends_with_the_outage_code(
    outage_rig: tuple[Rig, FakeOutage], monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, outage = outage_rig
    monkeypatch.setattr(router_outage, "HA_WAIT_SECONDS", 0.2)
    # TASK-82.2: the agent sets its on-failure result in [runtime]. HA is
    # down, so no reload applies the file: the seed is the last valid one.
    agent = await rig.add_agent()
    agent = await seed_runtime(
        rig.db, agent, {"on_failure": {"mode": "fixed", "value": "safe"}}
    )
    rig.handler(agent, FAILING)
    outage.down = True
    router = make_router(turns=None)
    router.code = rig.runtime
    await router.start(_router_ctx(rig, outage))
    try:
        # HA stays down: the handler does not run.
        result = await router.invoke(InvocationRequest(agent.id, "event"))
        assert (result.status, result.fallback_reason) == ("fallback", "ha_unavailable")
        assert result.result == "safe"
        assert await _count(rig) == 0

        # HA comes back during the wait: the handler runs.
        monkeypatch.setattr(router_outage, "HA_WAIT_SECONDS", 3600.0)
        handle = await router.submit(InvocationRequest(agent.id, "schedule"))
        await wait_until(lambda: outage.waiting == 1)
        outage.end()
        done = await handle.result()
        assert (done.status, done.path) == ("ok", "code"), done
        assert await _count(rig) == 1

        # A call does not wait: a caller waits for it.
        outage.down = True
        async with asyncio.timeout(WAIT_SECONDS):
            await router.invoke(InvocationRequest(agent.id, "invoke"))
        assert await _count(rig) == 2
    finally:
        await router.stop()


# --------------------------------------------------------- the waker


async def test_an_outage_record_adds_no_wake_reason(tmp_path: Path) -> None:
    db = await Database.open(tmp_path / "hagent.db")
    env: Env = _make_env(db, tmp_path)
    await env.waker.load()
    try:
        agent = await env.agent()
        base: dict[str, Any] = {
            "agent_id": agent.id,
            "kind": "event",
            "mode": "live",
            "started_at": START.isoformat(),
            "ended_at": START.isoformat(),
            "wall_ms": 1.0,
            "status": "failed",
            "fingerprint": "exception:KeyError:agent/a.py:handle",
            "warnings": [{"kind": "warning", "text": "HA is down", "count": 1}],
        }
        outage = CodeRecord(invocation_id="i1", failure="ha_unavailable", **base)
        await env.waker.record(outage)
        assert (await env.pending(agent)).empty()
        assert await env.turn() == []

        # The same failure with HA up wakes the agent.
        error = CodeRecord(invocation_id="i2", failure="exception", **base)
        await env.waker.record(error)
        wake = await env.pending(agent)
        assert list(wake.failures) == ["exception:KeyError:agent/a.py:handle"]
    finally:
        await env.waker.close()
        await db.close()


async def test_the_stale_output_check_waits_during_an_outage(tmp_path: Path) -> None:
    db = await Database.open(tmp_path / "hagent.db")
    env: Env = _make_env(db, tmp_path)
    await env.waker.load()
    outage = FakeOutage(down=True)
    env.waker.parts.outages = lambda: outage
    try:
        agent = await env.agent()
        since = (env.clock.now - timedelta(minutes=8)).isoformat()

        async def source(_agent: Any, _now: datetime) -> list[StaleOutput]:
            return [StaleOutput("mode", since, 300)]

        env.waker.parts.stale_outputs = source
        await env.waker.check_stale_outputs()
        assert (await env.pending(agent)).empty()
        outage.end()
        await env.waker.check_stale_outputs()
        assert list((await env.pending(agent)).failures) == ["stale_outputs:mode"]
    finally:
        await env.waker.close()
        await db.close()


# --------------------------------------------------- the rollback rates


def _row(path: str, reason: str | None, chain: list[dict[str, Any]]) -> Any:
    return {
        "path": path,
        "fallback_reason": reason,
        "handler_chain": json.dumps(chain),
    }


def test_outage_invocations_do_not_count_in_the_rollback_rates() -> None:
    assert not rollback._counts(_row("fallback", "ha_unavailable", []))
    assert rollback._counts(_row("fallback", "code_failed", []))
    for reason in (
        "states_unavailable: the HA state data is not current",
        "registry_unavailable: the HA registry data is not current",
        "HAConnectionError: not connected",
    ):
        step = {"outcome": "failed", "reason": reason}
        assert not rollback._failed(json.dumps([step])), reason
    # A refused service call while HA is up still counts.
    step = {"outcome": "failed", "reason": "ha_error: unknown service"}
    assert rollback._failed(json.dumps([step]))


# --------------------------------------------------- the pipeline agents


class _Fails:
    async def try_rules(self, request: RuleRequest) -> RuleOutcome:
        return RuleOutcome(
            answered=False,
            reason="rule_error",
            chain=(HandlerStep("r1", 1, "failed", "states_unavailable"),),
        )


async def test_a_pipeline_failure_during_an_outage_starts_no_turn(
    tmp_path: Path,
) -> None:
    async with harness(tmp_path) as h:
        turns = FakeTurns()
        router = make_router(turns, rules=_Fails())
        await router.start(context(h, tmp_path))
        try:
            agent = await h.agent()
            request = InvocationRequest(agent.id, "event")
            # HA is up: the failed handler goes to the fallback turn.
            up = await router.invoke(request)
            assert up.path == "agent_turn"
            assert len(turns.calls) == 1

            # HA restarts: no paid turn.
            await h.states._on_disconnect()
            down = await router.invoke(request)
            assert down.fallback_reason == "ha_unavailable"
            # The cache is current again, in the grace time.
            await h.states._reload()
            grace = await router.invoke(request)
            assert grace.fallback_reason == "ha_unavailable"
            assert len(turns.calls) == 1
        finally:
            await router.stop()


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


async def test_an_expired_episode_runs_the_handler_at_once(
    outage_rig: tuple[Rig, FakeOutage],
) -> None:
    """S1: after the bound the router does not wait. The failure counts as
    an agent error again."""
    rig, outage = outage_rig
    agent = await rig.add_agent()
    rig.handler(agent, FAILING)
    outage.down = True
    outage.masking = False
    router = make_router(turns=None)
    router.code = rig.runtime
    await router.start(_router_ctx(rig, outage))
    try:
        result = await asyncio.wait_for(
            router.invoke(InvocationRequest(agent.id, "event", data={"fail": True})),
            WAIT_SECONDS,
        )
        assert result.fallback_reason == "code_failed"
        assert await _count(rig) == 1
    finally:
        await router.stop()


async def test_an_app_stop_cancels_a_waiting_invocation_at_once(
    outage_rig: tuple[Rig, FakeOutage],
) -> None:
    """TASK-135 interaction: a job that waits for HA ends at once on an
    app stop. It does not wait for HA_WAIT_SECONDS."""
    rig, outage = outage_rig
    agent = await rig.add_agent()
    rig.handler(agent, FAILING)
    outage.down = True
    router = make_router(turns=None)
    router.code = rig.runtime
    await router.start(_router_ctx(rig, outage))
    handle = await router.submit(InvocationRequest(agent.id, "event"))
    await wait_until(lambda: outage.waiting == 1)
    await asyncio.wait_for(router.stop(), WAIT_SECONDS)
    result = await asyncio.wait_for(handle.result(), WAIT_SECONDS)
    assert result.fallback_reason == "app_stopped"
    assert await _count(rig) == 0


class _FailsFor:
    def __init__(self, reason: str) -> None:
        self.reason = reason

    async def try_rules(self, request: RuleRequest) -> RuleOutcome:
        return RuleOutcome(
            answered=False,
            reason="rule_error",
            chain=(HandlerStep("r1", 1, "failed", self.reason),),
        )


async def test_a_pipeline_bug_in_the_grace_time_gets_the_fallback_turn(
    tmp_path: Path,
) -> None:
    """S2: in the grace time HA is up. A failure that names no outage cause
    still gets the fallback turn."""
    async with harness(tmp_path) as h:
        turns = FakeTurns()
        router = make_router(turns, rules=_FailsFor("ValueError: bad"))
        await router.start(context(h, tmp_path))
        try:
            agent = await h.agent()
            request = InvocationRequest(agent.id, "event")
            await h.states._on_disconnect()
            # Not current: no paid turn, whatever the cause.
            down = await router.invoke(request)
            assert down.fallback_reason == "ha_unavailable"
            await h.states._reload()
            assert h.states.current
            grace = await router.invoke(request)
            assert grace.path == "agent_turn"
            assert len(turns.calls) == 1
        finally:
            await router.stop()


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
