"""Tests of the HA outage handling (TASK-136).

An HA outage is a time when the state cache is not current. A handler
failure in an outage or in its grace time is not an agent error: it does
not wake a code agent, it does not count toward a repair issue or a
rollback rate, and it starts no paid fallback turn. Code agent invocations
of events, schedules and inputs wait for HA (bounded).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.app import AppContext
from hagent_app.code.records import CodeRecord
from hagent_app.code.waker import failure_of
from hagent_app.config import Config
from hagent_app.guardrails import rollback
from hagent_app.ha.state_cache import OUTAGE_GRACE, StateCache
from hagent_app.outputs.staleness import StaleOutput
from hagent_app.router import InvocationRequest, RouterComponent
from hagent_app.router import component as router_component
from hagent_app.router.rules import HandlerStep, RuleOutcome, RuleRequest
from hagent_app.storage import Database
from helpers.code import Rig, make_rig
from helpers.tools import harness
from test_code_wakes import Env, _make_env
from test_router import FakeTurns, context

START = datetime(2026, 12, 2, 21, 30, tzinfo=UTC)

Listener = Callable[[], Awaitable[None]]


# ------------------------------------------------------------ the fakes


class FakeClient:
    """An HA client with a connection flag and the listeners."""

    def __init__(self) -> None:
        self.connected = False
        self.connects: list[Listener] = []
        self.disconnects: list[Listener] = []

    def add_connect_listener(self, listener: Listener) -> None:
        self.connects.append(listener)

    def add_disconnect_listener(self, listener: Listener) -> None:
        self.disconnects.append(listener)

    async def subscribe_events(self, handler: Any, event_type: str) -> None:
        return None

    async def get_states(self) -> list[dict[str, Any]]:
        return []

    async def connect(self) -> None:
        self.connected = True
        for listener in self.connects:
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
        self._up = asyncio.Event()

    @property
    def current(self) -> bool:
        return not self.down

    async def wait_current(self) -> None:
        while self.down:
            self._up.clear()
            await self._up.wait()

    def outage_overlaps(self, start: datetime, end: datetime) -> bool:
        return self.down or self.window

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
    await asyncio.wait_for(waiter, 1)
    # A current cache does not wait.
    await asyncio.wait_for(cache.wait_current(), 1)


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
    monkeypatch.setattr(router_component, "HA_WAIT_SECONDS", 0.2)
    agent = await rig.add_agent(on_failure={"mode": "fixed", "value": "safe"})
    rig.handler(agent, FAILING)
    outage.down = True
    router = RouterComponent(turns=None)  # type: ignore[arg-type]
    router.code = rig.runtime  # type: ignore[assignment]
    await router.start(_router_ctx(rig, outage))
    try:
        # HA stays down: the handler does not run.
        result = await router.invoke(InvocationRequest(agent.id, "event"))
        assert (result.status, result.fallback_reason) == ("fallback", "ha_unavailable")
        assert result.result == "safe"
        assert await _count(rig) == 0

        # HA comes back during the wait: the handler runs.
        handle = await router.submit(InvocationRequest(agent.id, "schedule"))
        await asyncio.sleep(0.05)
        outage.end()
        done = await handle.result()
        assert (done.status, done.path) == ("ok", "code"), done
        assert await _count(rig) == 1

        # A call does not wait: a caller waits for it.
        outage.down = True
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
        router = RouterComponent(turns, rules=_Fails())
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
