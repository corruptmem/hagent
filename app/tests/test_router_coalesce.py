"""Tests of coalesced invocations (task-57).

In mode ``queued``, waiting event and schedule invocations of one agent
merge into one invocation. The router fixtures come from ``test_router``:
``FakeTurns`` scripts the agent turns, so no test calls a provider or HA.
"""

from __future__ import annotations

import functools
from types import SimpleNamespace
from typing import Any

from hagent_app.agents import Agent
from hagent_app.inspection import queries as inspect_queries
from hagent_app.router import InvocationRequest, InvocationResult, RouterComponent
from hagent_app.router import store as router_store
from hagent_app.router.coalesce import COALESCED_KEY, MAX_ENTRIES, merge
from hagent_app.router.rules import RuleOutcome, RuleRequest
from hagent_app.turns.models import FollowUp
from helpers.wait import wait_until
from test_router import Env, env, req, started

__all__ = ["env"]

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


def sched(agent: Agent, item: str, note: str = "tick") -> InvocationRequest:
    """A schedule invocation as the scheduler makes it."""
    return InvocationRequest(
        agent.id,
        "schedule",
        data={
            "schedule": {
                "id": item,
                "type": "cron",
                "due_at": "2026-11-24T10:00:00+00:00",
                "missed_count": 1,
                "note": note,
            },
            "data": {"room": item},
        },
        caller={"schedule_id": item},
    )


# ------------------------------------------------------- the merge function


def test_merge_keeps_the_single_shape_and_adds_the_metadata() -> None:
    agent = AGENT
    head = ev(agent, "light.a", "on")
    merged = merge(head, ev(agent, "light.b", "on", sub="sub2"), "i2")
    merged = merge(merged, ev(agent, "light.a", "off"), "i3")
    merged = merge(merged, sched(agent, "s9"), "i4")
    data = merged.data
    assert merged.source == "event"
    assert merged.caller == head.caller
    # The head keeps its own subscription; a rule that reads it still works.
    assert data["subscription"]["id"] == "sub1"
    assert [c["entity_id"] for c in data["changes"]] == [
        "light.a",
        "light.b",
        "light.a",
    ]
    assert [c["subscription_id"] for c in data["changes"]] == ["sub1", "sub2", "sub1"]
    assert [c["latest"] for c in data["changes"]] == [False, True, True]
    assert data["latest"] == {
        "light.a": {"state": "off", "attributes": {}},
        "light.b": {"state": "on", "attributes": {}},
    }
    assert data["count"] == 3
    assert [s["id"] for s in data["subscriptions"]] == ["sub1", "sub2"]
    assert data["schedules"] == [
        {
            "id": "s9",
            "type": "cron",
            "due_at": "2026-11-24T10:00:00+00:00",
            "missed_count": 1,
            "note": "tick",
            "data": {"room": "s9"},
        }
    ]
    assert data[COALESCED_KEY] == {
        "invocation_ids": ["i2", "i3", "i4"],
        "sources": ["event", "schedule"],
        "omitted": 0,
    }
    # The head request does not change.
    assert "latest" not in head.data["changes"][0]


def test_merge_of_a_merged_part_keeps_its_parts() -> None:
    agent = AGENT
    first = merge(sched(agent, "s1"), sched(agent, "s2"), "i2")
    second = merge(ev(agent, "light.a", "on"), ev(agent, "light.b", "on"), "i4")
    merged = merge(first, second, "i3")
    assert merged.data["schedule"]["id"] == "s1"
    assert [s["id"] for s in merged.data["schedules"]] == ["s1", "s2"]
    assert [c["entity_id"] for c in merged.data["changes"]] == ["light.a", "light.b"]
    assert merged.data[COALESCED_KEY]["invocation_ids"] == ["i2", "i3", "i4"]
    assert merged.data["count"] == 2


def test_merge_limit_keeps_the_last_change_of_each_entity() -> None:
    agent = AGENT
    merged = ev(agent, "sensor.once", "1")
    for n in range(MAX_ENTRIES + 20):
        merged = merge(merged, ev(agent, "sensor.noisy", str(n)), f"i{n}")
    changes = merged.data["changes"]
    assert len(changes) == MAX_ENTRIES
    assert changes[0]["entity_id"] == "sensor.once"
    assert changes[0]["latest"] is True
    assert changes[-1]["new_state"]["state"] == str(MAX_ENTRIES + 19)
    assert merged.data["count"] == MAX_ENTRIES + 21
    assert merged.data[COALESCED_KEY]["omitted"] == 21
    assert set(merged.data["latest"]) == {"sensor.once", "sensor.noisy"}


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
    # 20 events while the first one runs: the queue holds 1, yet no event
    # gets queue_full.
    handles = [
        await env.router.submit(ev(agent, f"light.{'ab'[n % 2]}", str(n)))
        for n in range(20)
    ]
    head = handles[0]
    assert not head.done()
    results = [await h.result() for h in handles[1:]]
    assert {r.status for r in results} == {"coalesced"}
    assert {r.coalesced_into for r in results} == {head.invocation_id}
    assert {float(r.cost_usd) for r in results} == {0.0}
    for r in results:
        await _coalesced(env, r.invocation_id, head.invocation_id)
    assert results[0].to_data()["coalesced_into"] == head.invocation_id

    env.turns.calls[0].release.set()
    await first.result()
    await started(env.turns, 2)
    env.turns.calls[1].release.set()
    answer = await head.result()
    assert answer.status == "ok"
    assert len(env.turns.calls) == 2, "one turn answers the whole burst"
    data = env.turns.calls[1].turn.data
    assert [c["new_state"]["state"] for c in data["changes"]] == [
        str(n) for n in range(20)
    ]
    assert data["count"] == 20
    assert data["latest"] == {
        "light.a": {"state": "18", "attributes": {}},
        "light.b": {"state": "19", "attributes": {}},
    }
    assert data[COALESCED_KEY]["invocation_ids"] == [r.invocation_id for r in results]
    # The stored request of the head holds the merged data too.
    stored = (await env.row(head.invocation_id))["request"]["data"]
    assert (
        stored[COALESCED_KEY]["invocation_ids"] == data[COALESCED_KEY]["invocation_ids"]
    )
    # Only the head and the first invocation reach the result listeners.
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
    assert trace["coalesced"] == [r.invocation_id for r in results]


async def test_schedules_merge_and_name_each_schedule(env: Env) -> None:
    agent = await env.agent()
    env.turns.gated = True
    first = await env.router.submit(req(agent, "busy"))
    await started(env.turns, 1)
    head = await env.router.submit(sched(agent, "s1"))
    other = await env.router.submit(ev(agent, "light.a", "on"))
    late = await env.router.submit(sched(agent, "s2"))
    assert (await other.result()).status == "coalesced"
    assert (await late.result()).status == "coalesced"
    env.turns.gated = False
    env.turns.calls[0].release.set()
    await first.result()
    assert (await head.result()).status == "ok"
    data = env.turns.calls[1].turn
    assert data.source == "schedule"
    assert data.data["schedule"]["id"] == "s1"
    assert [s["id"] for s in data.data["schedules"]] == ["s1", "s2"]
    assert [c["entity_id"] for c in data.data["changes"]] == ["light.a"]
    assert data.data[COALESCED_KEY]["sources"] == ["schedule", "event"]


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
    assert (await merged.result()).coalesced_into == head.invocation_id
    for handle in (invoke, review, review2):
        assert not handle.done()
    env.turns.gated = False
    env.turns.calls[0].release.set()
    for handle in (first, head, invoke, review, review2, chat):
        assert (await handle.result()).status == "ok"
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
    head = await env.router.submit(ev(agent, "light.a", "1"))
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
    for handle in (head, follow, *peers):
        assert not handle.done()
        assert (await env.row(handle.invocation_id))["status"] == "queued"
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
    full = await (await env.router.submit(sched(only_events, "s2"))).result()
    assert full.error_code == "queue_full"
    await env.router.stop()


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
    assert "coalesced" not in env.turns.calls[2].turn.data
    await env.router.stop()


async def test_recovery_merges_the_waiting_rows(env: Env) -> None:
    agent = await env.agent()
    await env.router.stop()
    ids = ["a" * 32, "b" * 32, "c" * 32]
    for n, invocation_id in enumerate(ids):
        request = ev(agent, "light.a", str(n))
        await env.h.db.run(
            functools.partial(
                router_store.insert,
                invocation_id=invocation_id,
                request=request,
                status="queued",
            )
        )
    # A row that merged into the third one before the stop.
    early = ev(agent, "light.a", "x")
    await env.h.db.run(
        lambda c: router_store.insert_coalesced(c, "d" * 32, early, ids[2], early)
    )
    seen: list[InvocationResult] = []
    env.router = RouterComponent(env.turns)
    env.router.add_result_listener(seen.append)
    await env.router.start(env.ctx)
    await wait_until(lambda: len(seen) == 1)
    assert seen[0].invocation_id == ids[0]
    assert len(env.turns.calls) == 1
    assert env.turns.calls[0].turn.data[COALESCED_KEY]["invocation_ids"] == ids[1:]
    for invocation_id in (ids[1], ids[2], "d" * 32):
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


def test_the_definition_allows_only_event_and_schedule() -> None:
    from hagent_app.agents.definition import Concurrency  # noqa: PLC0415
    from pydantic import ValidationError  # noqa: PLC0415

    assert Concurrency().coalesce is True
    assert Concurrency().coalesce_sources == ["event", "schedule"]
    assert Concurrency(coalesce_sources=[]).coalesce_sources == []
    for bad in (["invoke"], ["peer"], ["chat"], ["review"], ["event", "event"]):
        try:
            Concurrency.model_validate({"coalesce_sources": bad})
        except ValidationError:
            continue
        msg = f"{bad} must be refused"
        raise AssertionError(msg)
