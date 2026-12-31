"""Tests of coalesced invocations (task-57).

In mode ``queued``, waiting invocations of one agent with the same merge key
(the source and the subscription or schedule ID) merge into one invocation.
The router fixtures come from ``test_router``: ``FakeTurns`` scripts the
agent turns, so no test calls a provider or HA. TASK-255.3 removed the
pipeline harness with its rule stage and its export of invocations, and
their cases.
"""

from __future__ import annotations

import functools
from types import SimpleNamespace
from typing import Any

from hagent_app.agents import Agent
from hagent_app.inspection import queries as inspect_queries
from hagent_app.router import InvocationRequest, InvocationResult
from hagent_app.router import store as router_store
from hagent_app.router.coalesce import COALESCED_KEY, merge
from helpers.turns_harness import turns_router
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


# ------------------------------------------------------------- the router


async def _coalesced(env: Env, invocation_id: str, head: str) -> None:
    row = await env.row(invocation_id)
    assert row["status"] == "coalesced"
    assert row["coalesced_into"] == head
    assert row["cost_pusd"] == 0
    assert row["path"] is None
    assert row["finished_at"] is not None


async def test_a_burst_merges_into_one_waiting_invocation(env: Env) -> None:
    agent = await env.agent(concurrency={"max_unanswered": 2})
    seen: list[InvocationResult] = []
    env.router.add_result_listener(seen.append)
    env.turns.gated = True
    first = await env.router.submit(ev(agent, "light.a", "on"))
    await started(env.turns, 1)
    # 20 events of one subscription while the first one runs: one place is
    # free, yet no event gets queue_full.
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
    env.router = turns_router(env.turns)
    env.router.add_result_listener(seen.append)
    await env.router.start(env.ctx)
    await wait_until(lambda: len(seen) == 1)
    assert seen[0].invocation_id == parts[0].invocation_id
    assert len(env.turns.calls) == 3
    states = [c["new_state"]["state"] for c in env.turns.calls[2].turn.data["changes"]]
    assert states == ["1", "2"]
    await _coalesced(env, parts[1].invocation_id, parts[0].invocation_id)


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
                arrival=n + 1,
            )
        )
    seen: list[InvocationResult] = []
    env.router = turns_router(env.turns)
    env.router.add_result_listener(seen.append)
    await env.router.start(env.ctx)
    await wait_until(lambda: len(seen) == 1)
    assert seen[0].invocation_id == ids[0]
    assert len(env.turns.calls) == 1
    assert env.turns.calls[0].turn.data[COALESCED_KEY]["count"] == 2
    for invocation_id in ids[1:]:
        await _coalesced(env, invocation_id, ids[0])
