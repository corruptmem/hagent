"""Tests of coalesced invocations (task-57).

In mode ``queued``, waiting invocations of one agent with the same merge key
(the source and the subscription or schedule ID) merge into one invocation.
The router fixtures come from ``test_router``: ``FakeTurns`` scripts the
agent turns, so no test calls a provider or HA.
"""

from __future__ import annotations

import functools
import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import Concurrency
from hagent_app.common.reviews import FollowUp
from hagent_app.inspection import queries as inspect_queries
from hagent_app.pipeline.stage import RuleOutcome, RuleRequest
from hagent_app.pipeline.turns import TurnHistory
from hagent_app.router import InvocationRequest, InvocationResult
from hagent_app.router import store as router_store
from hagent_app.router.coalesce import COALESCED_KEY, MAX_SCHEDULES, merge, merge_key
from helpers.router import make_router
from helpers.wait import wait_until
from pydantic import ValidationError
from test_router import Env, env, req, started

__all__ = ["env"]

LOCKED = "database is locked"

# An agent stand-in for the pure merge tests: they read only ``id``.
AGENT: Any = SimpleNamespace(id="a" * 32)


def ev(agent: Agent, entity: str, state: str, sub: str = "sub1") -> InvocationRequest:
    """An event invocation as the scheduler makes it, with one change."""
    return InvocationRequest(
        agent.id,
        "event",
        data={
            "subscription": {"id": sub, "event_type": "state_changed"},
            "count": 1,
            "changes": [
                {
                    "origin": "external",
                    "own": False,
                    "time": "2026-11-24T10:00:00+00:00",
                    "entity_id": entity,
                    "old_state": None,
                    "new_state": {"state": state, "attributes": {}},
                }
            ],
        },
        caller={"subscription_id": sub},
    )


def sched(agent: Agent, item: str, due: str = "10:00") -> InvocationRequest:
    """A schedule invocation as the scheduler makes it."""
    return InvocationRequest(
        agent.id,
        "schedule",
        data={
            "schedule": {
                "id": item,
                "type": "cron",
                "due_at": f"2026-11-24T{due}:00+00:00",
                "missed_count": 1,
            },
            "data": {"room": item},
        },
        caller={"schedule_id": item},
    )


# ------------------------------------------------------- the merge function


def test_merge_keeps_the_single_shape_and_adds_the_metadata() -> None:
    head = ev(AGENT, "light.a", "on")
    merged = merge(head, ev(AGENT, "light.b", "on"))
    merged = merge(merged, ev(AGENT, "light.a", "off"))
    data = merged.data
    assert merged.source == "event"
    assert merged.caller == head.caller
    assert data["subscription"]["id"] == "sub1"
    assert [c["entity_id"] for c in data["changes"]] == [
        "light.a",
        "light.b",
        "light.a",
    ]
    assert [c["latest"] for c in data["changes"]] == [False, True, True]
    assert data["latest"] == {
        "light.a": {"state": "off", "attributes": {}},
        "light.b": {"state": "on", "attributes": {}},
    }
    assert data["count"] == 3
    assert data[COALESCED_KEY] == {"count": 2, "omitted": 0}
    # The head request does not change.
    assert "latest" not in head.data["changes"][0]


def test_merge_of_schedules_lists_each_fire_within_a_limit() -> None:
    merged = sched(AGENT, "s1", "10:00")
    for minute in range(1, MAX_SCHEDULES + 5):
        merged = merge(merged, sched(AGENT, "s1", f"10:{minute:02d}"))
    data = merged.data
    assert data["schedule"]["due_at"] == "2026-11-24T10:00:00+00:00"
    assert len(data["schedules"]) == MAX_SCHEDULES
    assert data["schedules"][-1]["due_at"] == "2026-11-24T10:24:00+00:00"
    assert data["schedules"][-1]["data"] == {"room": "s1"}
    assert data[COALESCED_KEY] == {"count": MAX_SCHEDULES + 4, "omitted": 5}


def test_merge_of_a_merged_part_adds_its_parts() -> None:
    first = merge(ev(AGENT, "light.a", "1"), ev(AGENT, "light.a", "2"))
    second = merge(ev(AGENT, "light.b", "3"), ev(AGENT, "light.b", "4"))
    merged = merge(first, second)
    assert [c["new_state"]["state"] for c in merged.data["changes"]] == [
        "1",
        "2",
        "3",
        "4",
    ]
    assert merged.data["count"] == 4
    assert merged.data[COALESCED_KEY]["count"] == 3


def test_merge_limit_keeps_the_last_change_of_each_entity() -> None:
    merged = ev(AGENT, "sensor.once", "1")
    for n in range(30):
        merged = merge(merged, ev(AGENT, "sensor.noisy", str(n)), max_changes=10)
    changes = merged.data["changes"]
    assert len(changes) == 10
    assert changes[0]["entity_id"] == "sensor.once"
    assert changes[0]["latest"] is True
    assert changes[-1]["new_state"]["state"] == "29"
    assert merged.data["count"] == 31
    assert merged.data[COALESCED_KEY]["omitted"] == 21
    assert set(merged.data["latest"]) == {"sensor.once", "sensor.noisy"}


def test_merge_limit_holds_with_more_entities_than_the_limit() -> None:
    merged = ev(AGENT, "sensor.e0", "x")
    for n in range(1, 25):
        merged = merge(merged, ev(AGENT, f"sensor.e{n}", "x"), max_changes=10)
    assert len(merged.data["changes"]) == 10
    assert merged.data["changes"][-1]["entity_id"] == "sensor.e24"
    assert len(merged.data["latest"]) == 25


def test_merge_key_needs_the_source_and_its_item_id() -> None:
    assert merge_key(ev(AGENT, "light.a", "on", sub="s")) == ("event", "s")
    assert merge_key(sched(AGENT, "t")) == ("schedule", "t")
    assert merge_key(InvocationRequest(AGENT.id, "event")) is None
    assert merge_key(req(AGENT, "x")) is None
    review = InvocationRequest(AGENT.id, "review", caller={"schedule_id": "t"})
    assert merge_key(review) is None


def test_the_definition_allows_only_event_and_schedule() -> None:
    assert Concurrency().coalesce is True
    assert Concurrency().coalesce_sources == ["event", "schedule"]
    assert Concurrency().coalesce_max_changes == 100
    assert Concurrency(coalesce_sources=[]).coalesce_sources == []
    bad: list[dict[str, Any]] = [
        {"coalesce_sources": ["invoke"]},
        {"coalesce_sources": ["peer"]},
        {"coalesce_sources": ["chat"]},
        {"coalesce_sources": ["review"]},
        {"coalesce_sources": ["event", "event"]},
        {"coalesce_max_changes": 9},
        {"coalesce_max_changes": 1001},
    ]
    for data in bad:
        with pytest.raises(ValidationError):
            Concurrency.model_validate(data)


# ------------------------------------------------------------- the router


async def _coalesced(env: Env, invocation_id: str, head: str) -> None:
    row = await env.row(invocation_id)
    assert row["status"] == "coalesced"
    assert row["coalesced_into"] == head
    assert row["cost_pusd"] == 0
    assert row["path"] is None
    assert row["finished_at"] is not None


async def test_a_burst_merges_into_one_waiting_invocation(env: Env) -> None:
    agent = await env.agent(concurrency={"mode": "queued", "queue_size": 1})
    seen: list[InvocationResult] = []
    env.router.add_result_listener(seen.append)
    env.turns.gated = True
    first = await env.router.submit(ev(agent, "light.a", "on"))
    await started(env.turns, 1)
    # 20 events of one subscription while the first one runs: the queue
    # holds 1, yet no event gets queue_full.
    handles = [
        await env.router.submit(ev(agent, f"light.{'ab'[n % 2]}", str(n)))
        for n in range(20)
    ]
    head, parts = handles[0], handles[1:]
    assert not any(h.done() for h in handles)
    # The parts wait with the head; the head row is not written again.
    assert (await env.row(parts[0].invocation_id))["status"] == "queued"
    stored = (await env.row(head.invocation_id))["request"]["data"]
    assert COALESCED_KEY not in stored

    env.turns.calls[0].release.set()
    await first.result()
    await started(env.turns, 2)
    env.turns.calls[1].release.set()
    answer = await head.result()
    assert answer.status == "ok"
    assert len(env.turns.calls) == 2, "one turn answers the whole burst"
    results = [await h.result() for h in parts]
    assert {r.status for r in results} == {"coalesced"}
    assert {r.coalesced_into for r in results} == {head.invocation_id}
    assert {float(r.cost_usd) for r in results} == {0.0}
    assert results[0].to_data()["coalesced_into"] == head.invocation_id
    for r in results:
        await _coalesced(env, r.invocation_id, head.invocation_id)

    data = env.turns.calls[1].turn.data
    assert [c["new_state"]["state"] for c in data["changes"]] == [
        str(n) for n in range(20)
    ]
    assert data["count"] == 20
    assert data["latest"] == {
        "light.a": {"state": "18", "attributes": {}},
        "light.b": {"state": "19", "attributes": {}},
    }
    assert data[COALESCED_KEY] == {"count": 19, "omitted": 0}
    stored = (await env.row(head.invocation_id))["request"]["data"]
    assert stored[COALESCED_KEY] == {"count": 19, "omitted": 0}
    # Only the first invocation and the head reach the result listeners.
    assert {r.invocation_id for r in seen} == {
        first.invocation_id,
        head.invocation_id,
    }
    # The inspect API shows the link both ways.
    items = await env.h.db.run(
        lambda c: inspect_queries.list_invocations(
            c, inspect_queries.InvocationFilter(agent_id=agent.id, status="coalesced")
        )
    )
    assert len(items) == 19
    assert {i["coalesced_into"] for i in items} == {head.invocation_id}
    trace = await env.h.db.run(
        lambda c: inspect_queries.invocation_trace(c, head.invocation_id)
    )
    assert trace is not None
    assert trace["coalesced"] == {
        "count": 19,
        "invocation_ids": [r.invocation_id for r in results],
    }
    # The agent's export leaves the parts out: the head holds their data.
    exported = await TurnHistory(env.h.db).invocations(
        agent.id, "2000-01-01", None, 100
    )
    assert {e["invocation_id"] for e in exported} == {
        first.invocation_id,
        head.invocation_id,
    }
    assert exported[0]["coalesced_into"] is None


async def test_the_trace_lists_at_most_50_merged_ids(env: Env) -> None:
    agent = await env.agent(concurrency={"mode": "queued", "queue_size": 1})
    env.turns.gated = True
    busy = await env.router.submit(req(agent, "busy"))
    await started(env.turns, 1)
    handles = [await env.router.submit(ev(agent, "light.a", str(n))) for n in range(60)]
    env.turns.gated = False
    env.turns.calls[0].release.set()
    await busy.result()
    await handles[0].result()
    trace = await env.h.db.run(
        lambda c: inspect_queries.invocation_trace(c, handles[0].invocation_id)
    )
    assert trace is not None
    assert trace["coalesced"]["count"] == 59
    assert len(trace["coalesced"]["invocation_ids"]) == 50


async def test_two_subscriptions_never_merge(env: Env) -> None:
    """Each subscription has its own rule, and each rule sees its event."""
    answered: list[str] = []

    class Stage:
        async def try_rules(self, request: RuleRequest) -> RuleOutcome:
            data = request.request.turn_data
            sub = data.get("subscription", {}).get("id")
            schedule = data.get("schedule", {}).get("id")
            answered.append(f"{request.request.source}:{sub or schedule}")
            return RuleOutcome(answered=True, result="ok", rule_id="r")

    await env.router.stop()
    await env.restart_router(Stage())
    agent = await env.agent(concurrency={"mode": "queued", "queue_size": 5})
    env.turns.gated = True
    busy = await env.router.submit(req(agent, "busy", source="review"))
    await started(env.turns, 1)
    handles = [
        await env.router.submit(ev(agent, "binary_sensor.motion", "on", sub="S1")),
        await env.router.submit(ev(agent, "binary_sensor.door", "on", sub="S2")),
        await env.router.submit(sched(agent, "T1")),
        await env.router.submit(sched(agent, "T2")),
        await env.router.submit(ev(agent, "binary_sensor.motion", "off", sub="S1")),
        await env.router.submit(sched(agent, "T1", "10:05")),
    ]
    env.turns.calls[0].release.set()
    await busy.result()
    results = [await h.result() for h in handles]
    assert [r.status for r in results] == ["ok"] * 4 + ["coalesced"] * 2
    assert results[4].coalesced_into == handles[0].invocation_id
    assert results[5].coalesced_into == handles[2].invocation_id
    assert answered == ["event:S1", "event:S2", "schedule:T1", "schedule:T2"]


async def test_non_mergeable_sources_keep_their_order(env: Env) -> None:
    agent = await env.agent()
    env.turns.gated = True
    first = await env.router.submit(req(agent, "busy"))
    await started(env.turns, 1)
    head = await env.router.submit(ev(agent, "light.a", "1"))
    invoke = await env.router.submit(req(agent, "invoke"))
    review = await env.router.submit(req(agent, "review", source="review"))
    review2 = await env.router.submit(req(agent, "review2", source="review"))
    merged = await env.router.submit(ev(agent, "light.a", "2"))
    chat = await env.router.submit(
        req(agent, "chat", source="chat", conversation_id="chat")
    )
    for handle in (invoke, review, review2, merged):
        assert not handle.done()
    env.turns.gated = False
    env.turns.calls[0].release.set()
    for handle in (first, head, invoke, review, review2, chat):
        assert (await handle.result()).status == "ok"
    assert (await merged.result()).coalesced_into == head.invocation_id
    # The chat runs in its own lane; the agent lane keeps its order.
    lane = [
        c.turn.invocation_id
        for c in env.turns.calls
        if c.turn.invocation_id != chat.invocation_id
    ]
    assert lane == [
        first.invocation_id,
        head.invocation_id,
        invoke.invocation_id,
        review.invocation_id,
        review2.invocation_id,
    ]


async def test_follow_ups_and_peer_messages_never_merge(env: Env) -> None:
    agent = await env.agent(concurrency={"mode": "queued", "queue_size": 5})
    env.turns.gated = True
    first = await env.router.submit(req(agent, "busy"))
    await started(env.turns, 1)
    up = FollowUp(source="review", data={"reason": "instructions"})
    follow = await env.router.submit_follow_up(agent.id, up, after=first.invocation_id)
    peers = [
        await env.router.submit(
            InvocationRequest(
                agent.id,
                "peer",
                text=f"p{n}",
                caller={"peer": {"agent_id": "b" * 32, "agent_name": "B"}},
            )
        )
        for n in range(2)
    ]
    lane = env.router._lanes[agent.id]
    assert [j.id for j in lane.waiting] == [
        follow.invocation_id,
        *(p.invocation_id for p in peers),
    ]
    assert all(not j.parts for j in lane.waiting)
    await env.router.stop()


async def test_merging_can_be_turned_off_or_limited(env: Env) -> None:
    off = await env.agent(
        name="Off", concurrency={"mode": "queued", "queue_size": 1, "coalesce": False}
    )
    env.turns.gated = True
    await env.router.submit(ev(off, "light.a", "0"))
    await started(env.turns, 1)
    await env.router.submit(ev(off, "light.a", "1"))
    full = await (await env.router.submit(ev(off, "light.a", "2"))).result()
    assert full.error_code == "queue_full"

    only_events = await env.agent(
        name="Events",
        concurrency={"mode": "queued", "queue_size": 1, "coalesce_sources": ["event"]},
    )
    await env.router.submit(req(only_events, "busy"))
    await started(env.turns, 2)
    await env.router.submit(sched(only_events, "s1"))
    full = await (await env.router.submit(sched(only_events, "s1"))).result()
    assert full.error_code == "queue_full"
    await env.router.stop()


async def test_the_definition_sets_the_change_limit(env: Env) -> None:
    agent = await env.agent(
        concurrency={"mode": "queued", "queue_size": 1, "coalesce_max_changes": 10}
    )
    env.turns.gated = True
    busy = await env.router.submit(req(agent, "busy"))
    await started(env.turns, 1)
    handles = [await env.router.submit(ev(agent, "light.a", str(n))) for n in range(30)]
    env.turns.gated = False
    env.turns.calls[0].release.set()
    await busy.result()
    await handles[0].result()
    data = env.turns.calls[1].turn.data
    assert len(data["changes"]) == 10
    assert data["changes"][-1]["new_state"]["state"] == "29"
    assert data[COALESCED_KEY] == {"count": 29, "omitted": 20}


async def test_other_modes_never_merge(env: Env) -> None:
    agent = await env.agent(concurrency={"mode": "single"})
    env.turns.gated = True
    await env.router.submit(ev(agent, "light.a", "0"))
    await started(env.turns, 1)
    busy = await (await env.router.submit(ev(agent, "light.a", "1"))).result()
    assert busy.error_code == "busy"

    restart = await env.agent(name="Restart", concurrency={"mode": "restart"})
    one = await env.router.submit(ev(restart, "light.a", "0"))
    await started(env.turns, 2)
    two = await env.router.submit(ev(restart, "light.a", "1"))
    assert (await one.result()).status == "cancelled"
    await started(env.turns, 3)
    env.turns.calls[2].release.set()
    assert (await two.result()).status == "ok"
    assert COALESCED_KEY not in env.turns.calls[2].turn.data
    await env.router.stop()


async def test_a_stop_while_the_head_runs_keeps_its_parts(env: Env) -> None:
    agent = await env.agent(on_failure={"mode": "no_change"})
    env.turns.gated = True
    busy = await env.router.submit(req(agent, "busy"))
    await started(env.turns, 1)
    head = await env.router.submit(ev(agent, "light.a", "0"))
    parts = [await env.router.submit(ev(agent, "light.a", str(n))) for n in (1, 2)]
    env.turns.calls[0].release.set()
    await busy.result()
    await started(env.turns, 2)
    await env.router.stop()
    stopped = await head.result()
    assert stopped.fallback_reason == "app_stopped"
    for part in parts:
        assert (await part.result()).error_code == "not_running"
        row = await env.row(part.invocation_id)
        assert (row["status"], row["coalesced_into"]) == ("queued", None)

    # The next start runs the parts again, merged into one invocation.
    env.turns.gated = False
    seen: list[InvocationResult] = []
    env.router = make_router(env.turns)
    env.router.add_result_listener(seen.append)
    await env.router.start(env.ctx)
    await wait_until(lambda: len(seen) == 1)
    assert seen[0].invocation_id == parts[0].invocation_id
    assert len(env.turns.calls) == 3
    states = [c["new_state"]["state"] for c in env.turns.calls[2].turn.data["changes"]]
    assert states == ["1", "2"]
    await _coalesced(env, parts[1].invocation_id, parts[0].invocation_id)


async def test_a_cancelled_head_cancels_its_parts(env: Env) -> None:
    agent = await env.agent()
    env.turns.gated = True
    busy = await env.router.submit(req(agent, "busy"))
    await started(env.turns, 1)
    head = await env.router.submit(ev(agent, "light.a", "0"))
    part = await env.router.submit(ev(agent, "light.a", "1"))
    assert await env.router.cancel(head.invocation_id)
    assert (await head.result()).status == "cancelled"
    result = await part.result()
    assert (result.status, result.coalesced_into) == ("cancelled", head.invocation_id)
    row = await env.row(part.invocation_id)
    assert (row["status"], row["coalesced_into"]) == ("cancelled", head.invocation_id)
    # A new event after the cancel waits on its own.
    later = await env.router.submit(ev(agent, "light.a", "2"))
    env.turns.gated = False
    env.turns.calls[0].release.set()
    await busy.result()
    assert (await later.result()).status == "ok"


async def test_a_failed_record_of_the_parts_keeps_them_queued(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: Any) -> None:
        raise sqlite3.OperationalError(LOCKED)

    monkeypatch.setattr(router_store, "settle_parts", broken)
    agent = await env.agent()
    env.turns.gated = True
    await env.router.submit(req(agent, "busy"))
    await started(env.turns, 1)
    head = await env.router.submit(ev(agent, "light.a", "0"))
    part = await env.router.submit(ev(agent, "light.a", "1"))
    env.turns.gated = False
    env.turns.calls[0].release.set()
    assert (await head.result()).status == "ok"
    assert (await part.result()).error_code == "not_running"
    assert (await env.row(part.invocation_id))["status"] == "queued"


async def test_a_failed_insert_does_not_merge(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await env.agent()
    env.turns.gated = True
    busy = await env.router.submit(req(agent, "busy"))
    await started(env.turns, 1)
    head = await env.router.submit(ev(agent, "light.a", "0"))

    def broken(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError(LOCKED)

    monkeypatch.setattr(router_store, "insert", broken)
    with pytest.raises(sqlite3.OperationalError):
        await env.router.submit(ev(agent, "light.a", "1"))
    monkeypatch.undo()
    env.turns.gated = False
    env.turns.calls[0].release.set()
    await busy.result()
    await head.result()
    assert COALESCED_KEY not in env.turns.calls[1].turn.data


async def test_recovery_merges_the_waiting_rows(env: Env) -> None:
    agent = await env.agent()
    await env.router.stop()
    ids = ["a" * 32, "b" * 32, "c" * 32]
    for n, invocation_id in enumerate(ids):
        await env.h.db.run(
            functools.partial(
                router_store.insert,
                invocation_id=invocation_id,
                request=ev(agent, "light.a", str(n)),
                status="queued",
            )
        )
    seen: list[InvocationResult] = []
    env.router = make_router(env.turns)
    env.router.add_result_listener(seen.append)
    await env.router.start(env.ctx)
    await wait_until(lambda: len(seen) == 1)
    assert seen[0].invocation_id == ids[0]
    assert len(env.turns.calls) == 1
    assert env.turns.calls[0].turn.data[COALESCED_KEY]["count"] == 2
    for invocation_id in ids[1:]:
        await _coalesced(env, invocation_id, ids[0])


async def test_a_rule_that_matched_one_event_matches_the_burst(env: Env) -> None:
    """The handler stage receives the merged data with the single shape."""

    def matches(data: Any) -> bool:
        # A rule written for one event: any change of light.a to "on".
        return any(
            c["entity_id"] == "light.a" and c["new_state"]["state"] == "on"
            for c in data["changes"]
        )

    seen: list[dict[str, Any]] = []

    class Stage:
        async def try_rules(self, request: RuleRequest) -> RuleOutcome:
            data = request.request.turn_data
            seen.append(data)
            if matches(data):
                return RuleOutcome(answered=True, result="lit", rule_id="r1")
            return RuleOutcome(answered=False, reason="no_match")

    await env.router.stop()
    await env.restart_router(Stage())
    agent = await env.agent()
    single = await env.router.invoke(ev(agent, "light.a", "on"))
    assert (single.path, single.result) == ("rule", "lit")

    env.turns.gated = True
    busy = await env.router.submit(req(agent, "busy"))
    await started(env.turns, 1)
    head = await env.router.submit(ev(agent, "light.b", "on"))
    await env.router.submit(ev(agent, "light.a", "on"))
    await env.router.submit(ev(agent, "light.b", "off"))
    env.turns.calls[0].release.set()
    await busy.result()
    burst = await head.result()
    assert (burst.path, burst.result) == ("rule", "lit")
    assert len(env.turns.calls) == 1
    assert seen[-1]["latest"]["light.b"] == {"state": "off", "attributes": {}}
