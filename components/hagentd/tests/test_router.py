"""Tests of the router (task-12): modes, Assist lanes, fallback, restart.

The agent turns come from ``FakeTurns``, a scripted turn component, through
the fake harness of ``helpers/turns_harness.py``. No test calls a provider
or a live HA instance. TASK-255.3 removed the pipeline harness with its
rule stage, its review prompt and its turn runner, and their tests.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.app import AppContext
from hagent_app.common.triggers import MAX_TRIGGER_CHANGES
from hagent_app.config import Config
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.providers import (
    BudgetExceededError,
    ProviderHTTPError,
)
from hagent_app.router import (
    InvocationRequest,
    InvocationResult,
    RetryPolicy,
    RouterComponent,
    RouterNotRunningError,
    retryable,
)
from hagent_app.router import store as router_store
from hagent_app.tools import StateView
from helpers.other_kind import other_kind
from helpers.tools import Harness, harness
from helpers.turns_harness import TurnInput, TurnResult, TurnsHarness, turns_router
from helpers.wait import WAIT_SECONDS, wait_until
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

type Behaviour = Callable[[Agent, TurnInput], Awaitable[TurnResult]]


# ------------------------------------------------------------------ fakes


@dataclass
class TurnCall:
    agent: Agent
    turn: TurnInput
    states: StateView | None
    release: asyncio.Event = field(default_factory=asyncio.Event)
    cancelled: bool = False


class FakeTurns:
    """A turn component. Each turn waits for ``release`` if ``gated``."""

    def __init__(self) -> None:
        self.calls: list[TurnCall] = []
        self.gated = False
        self.behaviour: Behaviour = ok_text
        self.running = 0
        self.max_running = 0

    async def run_turn(
        self, agent: Agent, turn: TurnInput, *, states: StateView | None = None
    ) -> TurnResult:
        call = TurnCall(agent, turn, states)
        self.calls.append(call)
        self.running += 1
        self.max_running = max(self.max_running, self.running)
        try:
            if self.gated:
                await call.release.wait()
            return await self.behaviour(agent, turn)
        except asyncio.CancelledError:
            call.cancelled = True
            raise
        finally:
            self.running -= 1


async def ok_text(agent: Agent, turn: TurnInput) -> TurnResult:
    return TurnResult(
        status="ok",
        result=turn.data.get("text", "done"),
    )


def failing(stop_reason: str, status: str = "failed") -> Behaviour:
    async def behaviour(agent: Agent, turn: TurnInput) -> TurnResult:
        return TurnResult(
            status=status,  # type: ignore[arg-type]
            stop_reason=stop_reason,
            error=f"{stop_reason} happened",
        )

    return behaviour


async def raising(agent: Agent, turn: TurnInput) -> TurnResult:
    msg = "the turns component is not running"
    raise RuntimeError(msg)


@dataclass
class Env:
    h: Harness
    ctx: AppContext
    turns: FakeTurns
    router: RouterComponent

    async def agent(self, **changes: Any) -> Agent:
        # The fake harness binds to the machine kind (helpers/turns_harness.py).
        changes.setdefault("kind", "machine")
        return await self.h.agent(**changes)

    async def edit(self, agent: Agent, **changes: Any) -> Agent:
        data = agent.definition.to_data()
        data.update(changes)
        return await self.h.agents.update(
            agent.id, AgentDefinition.from_json(json.dumps(data))
        )

    async def row(self, invocation_id: str) -> dict[str, Any]:
        row = await self.h.db.run(lambda c: router_store.get(c, invocation_id))
        assert row is not None
        return row

    async def restart_router(self) -> RouterComponent:
        self.router = turns_router(self.turns)
        await self.router.start(self.ctx)
        return self.router


def context(h: Harness, tmp_path: Path) -> AppContext:
    config = Config(ha_url=h.ha.url, ha_token=h.ha.token, data_dir=tmp_path)
    return AppContext(config, h.db, h.client, h.states, "test-installation")


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with harness(tmp_path) as h:
        ctx = context(h, tmp_path)
        turns = FakeTurns()
        router = turns_router(turns)
        await router.start(ctx)
        value = Env(h, ctx, turns, router)
        try:
            yield value
        finally:
            await value.router.stop()


def req(agent: Agent, text: str = "hi", **fields: Any) -> InvocationRequest:
    fields.setdefault("source", "invoke")
    return InvocationRequest(agent.id, text=text, **fields)


async def started(turns: FakeTurns, count: int) -> None:
    await wait_until(lambda: len(turns.calls) >= count)


# ---------------------------------------------------- AC1: the limit


def _trigger_turn(agent: Agent, trigger_id: str, **extra: Any) -> InvocationRequest:
    block = {"id": trigger_id, "type": "time", "deliver": "conversation", **extra}
    return InvocationRequest(
        agent.id,
        "review",
        data={"review": {"reason": "trigger", "trigger": block}},
        caller={"review": "trigger", "trigger_id": trigger_id},
    )


async def test_a_waiting_conversation_trigger_takes_its_next_fire(
    env: Env,
) -> None:
    """TASK-160: fires of one conversation trigger do not stack up behind a
    busy agent. Another trigger, and a fire while the turn runs, still get
    their own turn."""
    agent = await env.agent()
    env.turns.gated = True
    user = await env.router.submit(req(agent, "user work"))
    await started(env.turns, 1)
    first = await env.router.submit(_trigger_turn(agent, "t1"))
    again = await env.router.submit(_trigger_turn(agent, "t1"))
    other = await env.router.submit(_trigger_turn(agent, "t2"))
    assert again.invocation_id == first.invocation_id
    assert other.invocation_id != first.invocation_id
    env.turns.calls[0].release.set()
    assert (await user.result()).status == "ok"
    await started(env.turns, 2)
    # t1 runs now: a new fire of t1 waits for its own turn.
    later = await env.router.submit(_trigger_turn(agent, "t1"))
    assert later.invocation_id != first.invocation_id
    for n in range(1, 4):
        env.turns.calls[n].release.set()
        if n < 3:
            await started(env.turns, n + 2)
    for handle in (first, other, later):
        assert (await handle.result()).status == "ok"
    assert len(env.turns.calls) == 4


async def test_a_conversation_trigger_joins_only_its_own_inbox(env: Env) -> None:
    """TASK-266.2: a fire for another inbox never joins the waiting turn."""
    agent = await env.agent()
    env.turns.gated = True
    runs = await env.router.submit(_trigger_turn(agent, "t1"))
    await started(env.turns, 1)
    waits = await env.router.submit(_trigger_turn(agent, "t1"))
    named = await env.router.submit(
        dataclasses.replace(_trigger_turn(agent, "t1"), inbox="sensors")
    )
    assert len({h.invocation_id for h in (runs, waits, named)}) == 3
    # Its own queue: it does not wait for the turn of ``default``.
    await started(env.turns, 2)
    # A second fire that waits joins its own inbox, and the inbox stays.
    fire = dataclasses.replace(_trigger_turn(agent, "t1"), inbox="sensors")
    more = await env.router.submit(fire)
    assert (await env.router.submit(fire)).invocation_id == more.invocation_id
    assert (await env.row(more.invocation_id))["request"]["inbox"] == "sensors"
    # Two turns run. The count for the status sensor is about ``default``.
    assert len(env.turns.calls) == 2
    assert env.router.running_count(agent.id) == 1
    for n in range(4):
        await started(env.turns, n + 1)
        env.turns.calls[n].release.set()
    for handle in (runs, waits, named, more):
        assert (await handle.result()).status == "ok"


async def test_a_waiting_invocation_keeps_its_inbox_after_a_restart(env: Env) -> None:
    agent = await env.agent()
    env.turns.gated = True
    await env.router.submit(req(agent, "runs", inbox="sensors"))
    await started(env.turns, 1)
    waits = await env.router.submit(req(agent, "waits", inbox="sensors"))
    await env.router.stop()
    env.turns.gated = False
    env.turns.calls.clear()
    router = await env.restart_router()
    await started(env.turns, 1)
    await wait_until(lambda: not any(i.running for i in router._lanes.values()))
    row = await env.row(waits.invocation_id)
    assert (row["status"], row["request"]["inbox"]) == ("ok", "sensors")


async def test_a_joined_trigger_fire_merges_its_changes(env: Env) -> None:
    """TASK-160: a fire that joins the waiting review of its trigger adds
    its changes and counts to the trigger block. The first due time stays,
    and at most ``MAX_TRIGGER_CHANGES`` changes stay, the newest."""
    agent = await env.agent()
    env.turns.gated = True
    user = await env.router.submit(req(agent, "user work"))
    await started(env.turns, 1)
    first = await env.router.submit(
        _trigger_turn(
            agent,
            "t1",
            type="event",
            due_at="2026-12-01T00:00:00+00:00",
            missed_count=1,
            count=6,
            changes=[{"n": n} for n in range(6)],
        )
    )
    again = await env.router.submit(
        _trigger_turn(
            agent,
            "t1",
            type="event",
            due_at="2026-12-01T00:05:00+00:00",
            missed_count=1,
            count=6,
            changes=[{"n": n} for n in range(6, 12)],
        )
    )
    assert again.invocation_id == first.invocation_id
    env.turns.calls[0].release.set()
    await started(env.turns, 2)
    env.turns.calls[1].release.set()
    assert (await first.result()).status == "ok"
    assert (await user.result()).status == "ok"
    block = env.turns.calls[1].turn.data["review"]["trigger"]
    assert block["count"] == 12
    assert block["missed_count"] == 2
    assert block["due_at"] == "2026-12-01T00:00:00+00:00"
    assert block["changes"] == [{"n": n} for n in range(12 - MAX_TRIGGER_CHANGES, 12)]


async def test_queued_runs_in_order_and_refuses_when_full(env: Env) -> None:
    agent = await env.agent(concurrency={"max_unanswered": 3})
    env.turns.gated = True
    handles = [await env.router.submit(req(agent, f"m{i}")) for i in range(3)]
    full = await (await env.router.submit(req(agent, "m3"))).result()
    assert full.status == "error"
    assert full.error_code == "queue_full"

    await started(env.turns, 1)
    for i in range(3):
        assert len(env.turns.calls) == i + 1, "only one invocation runs"
        env.turns.calls[i].release.set()
        result = await handles[i].result()
        assert result.status == "ok"
        assert result.result == f"m{i}"
        if i < 2:
            await started(env.turns, i + 2)
    assert env.turns.max_running == 1
    assert [c.turn.data["text"] for c in env.turns.calls] == ["m0", "m1", "m2"]
    assert (await env.row(full.invocation_id))["error_code"] == "queue_full"


async def test_a_limit_of_one_refuses_while_one_runs(env: Env) -> None:
    agent = await env.agent(concurrency={"max_unanswered": 1})
    env.turns.gated = True
    first = await env.router.submit(req(agent, "a"))
    await started(env.turns, 1)
    busy = await env.router.invoke(req(agent, "b"))
    assert busy.status == "error"
    assert busy.error_code == "queue_full"
    assert len(env.turns.calls) == 1

    env.turns.calls[0].release.set()
    assert (await first.result()).result == "a"
    env.turns.gated = False
    assert (await env.router.invoke(req(agent, "c"))).result == "c"


async def test_a_newer_invocation_replaces_the_running_one(env: Env) -> None:
    agent = await env.agent(
        concurrency={"max_unanswered": 1, "when_full": "replace_oldest"}
    )
    env.turns.gated = True
    first = await env.router.submit(req(agent, "old"))
    await started(env.turns, 1)
    second = await env.router.submit(req(agent, "new"))

    old = await first.result()
    assert old.status == "cancelled"
    assert old.error_code == "cancelled"
    assert env.turns.calls[0].cancelled
    await started(env.turns, 2)
    env.turns.calls[1].release.set()
    new = await second.result()
    assert new.status == "ok"
    assert new.result == "new"
    assert (await env.row(old.invocation_id))["status"] == "cancelled"


async def test_a_cancel_before_the_first_step_is_recorded(env: Env) -> None:
    """The row must not stay ``queued``: it would run after a restart."""
    agent = await env.agent()
    handle = await env.router.submit(req(agent, "a"))
    (job,) = next(iter(env.router._lanes.values())).running
    assert not job.begun
    assert await env.router.cancel(handle.invocation_id)
    result = await asyncio.wait_for(handle.result(), WAIT_SECONDS)
    assert result.status == "cancelled"
    assert (await env.row(handle.invocation_id))["status"] == "cancelled"
    assert env.turns.calls == []


async def test_cancel_stops_a_queued_or_running_invocation(env: Env) -> None:
    agent = await env.agent()
    env.turns.gated = True
    running = await env.router.submit(req(agent, "a"))
    waiting = await env.router.submit(req(agent, "b"))
    await started(env.turns, 1)
    assert await env.router.cancel(waiting.invocation_id)
    assert (await waiting.result()).status == "cancelled"
    assert await env.router.cancel(running.invocation_id)
    assert (await running.result()).status == "cancelled"
    assert not await env.router.cancel("0" * 32)
    assert len(env.turns.calls) == 1


async def test_turned_off_and_unknown_agents_are_refused(env: Env) -> None:
    agent = await env.agent()
    await env.h.agents.set_enabled(agent.id, False)
    off = await env.router.invoke(req(agent))
    assert off.status == "error"
    assert off.error_code == "agent_off"
    assert (await env.row(off.invocation_id))["status"] == "error"
    unknown = await env.router.invoke(InvocationRequest("f" * 32, "invoke"))
    assert unknown.error_code == "agent_not_found"
    assert env.turns.calls == []


async def test_agent_turned_off_while_queued_does_not_run(env: Env) -> None:
    agent = await env.agent()
    env.turns.gated = True
    first = await env.router.submit(req(agent, "a"))
    second = await env.router.submit(req(agent, "b"))
    await started(env.turns, 1)
    await env.h.agents.set_enabled(agent.id, False)
    env.turns.calls[0].release.set()
    assert (await first.result()).status == "ok"
    assert (await second.result()).error_code == "agent_off"
    assert len(env.turns.calls) == 1


class PausingDb:
    """A database wrapper that holds the router's queue insert until
    ``release`` is set. Other calls pass at once."""

    def __init__(self, db: Any) -> None:
        self._db = db
        self.armed = False
        self.waiting = asyncio.Event()
        self.release = asyncio.Event()

    async def run(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        if self.armed and "insert" in fn.__code__.co_names:
            self.armed = False
            self.waiting.set()
            await self.release.wait()
        return await self._db.run(fn)

    async def close(self) -> None:
        await self._db.close()


async def test_a_job_that_ends_during_submit_keeps_the_lane(env: Env) -> None:
    agent = await env.agent()
    await env.router.stop()
    db = PausingDb(env.h.db)
    ctx = AppContext(env.ctx.config, db, env.ctx.ha, env.ctx.states, "x")  # type: ignore[arg-type]
    env.router = turns_router(env.turns)
    await env.router.start(ctx)
    env.turns.gated = True

    first = await env.router.submit(req(agent, "a"))
    await started(env.turns, 1)
    db.armed = True
    second_task = asyncio.create_task(env.router.submit(req(agent, "b")))
    await db.waiting.wait()
    # The first invocation ends while the second one is in its insert.
    env.turns.calls[0].release.set()
    assert (await first.result()).result == "a"
    db.release.set()
    second = await second_task
    await started(env.turns, 2)
    third = await env.router.submit(req(agent, "c"))
    # The third invocation waits behind the second one in the same lane.
    lane = env.router._lanes[agent.id]
    assert [j.id for j in lane.waiting] == [third.invocation_id]
    assert [j.id for j in lane.running] == [second.invocation_id]
    env.turns.calls[1].release.set()
    assert (await second.result()).result == "b"
    await started(env.turns, 3)
    env.turns.calls[2].release.set()
    assert (await third.result()).result == "c"
    assert env.turns.max_running == 1


# ------------------------------------------------------- AC2: Assist lanes


async def test_assist_conversations_have_their_own_queues(env: Env) -> None:
    # A machine agent takes no Assist requests, so a second harness kind
    # stands for a harness that does.
    with other_kind() as kind:
        env.router.harnesses.bind(TurnsHarness(env.turns, DESCRIPTORS.get(kind)))
        agent = await env.agent(kind=kind, assist={"enabled": True})
        env.turns.gated = True
        background = await env.router.submit(req(agent, "bg"))
        await started(env.turns, 1)

        c1 = await env.router.submit(
            req(agent, "c1-a", source="assist", conversation_id="c1")
        )
        c2 = await env.router.submit(
            req(agent, "c2-a", source="assist", conversation_id="c2")
        )
        c1b = await env.router.submit(
            req(agent, "c1-b", source="assist", conversation_id="c1")
        )
        # The background invocation and both conversations run at once. The
        # second message of conversation c1 waits for the first one.
        await started(env.turns, 3)
        await asyncio.sleep(0)
        texts = [c.turn.data["text"] for c in env.turns.calls]
        assert texts == ["bg", "c1-a", "c2-a"]
        assert env.turns.calls[1].turn.conversation_id == "c1"

        env.turns.calls[1].release.set()
        assert (await c1.result()).result == "c1-a"
        await started(env.turns, 4)
        assert env.turns.calls[3].turn.data["text"] == "c1-b"
        for call in env.turns.calls:
            call.release.set()
        assert (await c1b.result()).result == "c1-b"
        assert (await c2.result()).result == "c2-a"
        assert (await background.result()).result == "bg"
        row = await env.row(c1.invocation_id)
        assert row["queue_key"] == f"{agent.id}/assist:c1"
        assert row["source_key"] == "assist:c1"


# ----------------------------------------- AC3: changes between invocations


# ----------------------------------------------------------- AC4: fallback

CAUSES = [
    ("budget", "budget"),
    ("provider_error", "provider_unreachable"),
    ("tool_call_limit", "tool_call_limit"),
    ("token_limit", "token_limit"),
    ("error", "turn_failed"),
]


@pytest.mark.parametrize(("stop_reason", "reason"), CAUSES)
async def test_fallback_modes_for_each_cause(
    env: Env, stop_reason: str, reason: str
) -> None:
    status = "stopped" if stop_reason.endswith("_limit") else "failed"
    agents = {
        "last_result": await env.agent(name="last"),
        "fixed": await env.agent(
            name="fixed", on_failure={"mode": "fixed", "value": {"target": 18}}
        ),
        "no_change": await env.agent(name="none", on_failure={"mode": "no_change"}),
        "error": await env.agent(name="err", on_failure={"mode": "error"}),
    }
    # One earlier result for the last_result agent, from the same source.
    assert (await env.router.invoke(req(agents["last_result"], "earlier"))).ok
    env.turns.behaviour = failing(stop_reason, status)

    results: dict[str, InvocationResult] = {}
    for mode, agent in agents.items():
        results[mode] = await env.router.invoke(req(agent, "now"))

    expected = {
        "last_result": ("fallback", "earlier", None),
        "fixed": ("fallback", {"target": 18}, None),
        "no_change": ("fallback", None, None),
        "error": ("error", None, "fallback_error"),
    }
    for mode, (status_, value, code) in expected.items():
        result = results[mode]
        assert (result.status, result.result, result.error_code) == (
            status_,
            value,
            code,
        ), mode
        assert result.path == "fallback"
        assert result.fallback_reason == reason
        row = await env.row(result.invocation_id)
        assert row["path"] == "fallback"
        assert row["fallback_reason"] == reason


async def test_last_result_without_an_earlier_result_is_an_error(env: Env) -> None:
    agent = await env.agent()
    # A result from another source does not count.
    assert (await env.router.invoke(req(agent, "x", source="schedule"))).ok
    env.turns.behaviour = failing("budget")
    result = await env.router.invoke(req(agent))
    assert result.status == "error"
    assert result.error_code == "no_last_result"
    assert result.fallback_reason == "budget"
    # A fallback result does not become the next last result.
    again = await env.router.invoke(req(agent))
    assert again.error_code == "no_last_result"


ROOM = {"type": "object", "properties": {"room": {"type": "string"}}}
COUNT = {"type": "object", "properties": {"count": {"type": "integer"}}}


@pytest.mark.parametrize(
    ("asked", "earlier", "found"),
    [
        ({"result_key": "a"}, {"result_key": "a"}, True),
        ({"result_key": "a"}, {"result_key": "b"}, False),
        ({"result_key": "a"}, {}, False),
        ({}, {"result_key": "a"}, False),
        ({"result_schema": ROOM}, {"result_schema": ROOM}, True),
        ({"result_schema": ROOM}, {"result_schema": COUNT}, False),
        ({"result_schema": ROOM}, {}, False),
        ({}, {"result_schema": ROOM}, False),
        ({"result_key": "a", "source": "ai_task"}, {"result_key": "a"}, False),
    ],
)
async def test_the_last_result_answers_only_the_same_question(
    env: Env, asked: dict[str, Any], earlier: dict[str, Any], found: bool
) -> None:
    """TASK-293.4: the same agent, source, key and schema."""
    agent, other = await env.agent(), await env.agent(name="other")
    # The answers of other questions are newer.
    for request in (
        req(agent, "right", **earlier),
        req(agent, "newer", result_key="z", result_schema=COUNT),
        req(other, "other", **asked),
    ):
        assert (await env.router.invoke(request)).ok
    env.turns.behaviour = failing("budget")
    result = await env.router.invoke(req(agent, **asked))
    if found:
        assert (result.status, result.result) == ("fallback", "right")
    else:
        assert (result.status, result.error_code) == ("error", "no_last_result")


@pytest.mark.parametrize("key", [None, "plan"])
async def test_the_last_result_needs_the_same_source_in_a_conversation(
    env: Env, key: str | None
) -> None:
    """The sources of one conversation have one label, but not one question."""
    agent = await env.agent()

    def ask(source: str) -> InvocationRequest:
        return InvocationRequest(
            agent.id,
            source,
            text="q",
            conversation_id="c1",
            result_key=key,
            result_schema=ROOM,
        )

    assert (await env.router.invoke(ask("invoke"))).ok
    env.turns.behaviour = failing("budget")
    assert (await env.router.invoke(ask("ai_task"))).error_code == "no_last_result"
    assert (await env.router.invoke(ask("invoke"))).status == "fallback"


async def test_the_order_of_the_schema_keys_does_not_matter(env: Env) -> None:
    agent = await env.agent()
    one = {
        "type": "object",
        "properties": {"a": {"type": "string", "enum": ["x", "y"]}},
    }
    two = {
        "properties": {"a": {"enum": ["x", "y"], "type": "string"}},
        "type": "object",
    }
    # The order of a list has a meaning.
    other = {
        "type": "object",
        "properties": {"a": {"type": "string", "enum": ["y", "x"]}},
    }
    assert (await env.router.invoke(req(agent, result_schema=one))).ok
    env.turns.behaviour = failing("budget")
    same = await env.router.invoke(req(agent, result_schema=two))
    assert same.status == "fallback"
    changed = await env.router.invoke(req(agent, result_schema=other))
    assert changed.error_code == "no_last_result"


@pytest.mark.parametrize("key", ["", "  ", "x" * 201])
def test_a_bad_result_key_is_refused(key: str) -> None:
    with pytest.raises(ValueError, match="result_key"):
        InvocationRequest("a" * 32, "invoke", result_key=key)


async def test_a_turn_that_cannot_start_returns_the_fallback(env: Env) -> None:
    agent = await env.agent(on_failure={"mode": "no_change"})
    env.turns.behaviour = raising
    result = await env.router.invoke(req(agent))
    assert result.status == "fallback"
    assert result.fallback_reason == "runtime_unavailable"
    assert result.error is not None
    assert "not running" in result.error


# ------------------------------------------------------ AC5: restart safety


async def _insert(env: Env, agent: Agent, invocation_id: str, text: str) -> None:
    request = req(agent, text)
    await env.h.db.run(
        lambda c: router_store.insert(c, invocation_id, request, status="queued")
    )


async def test_crash_resumes_queued_and_fails_running(env: Env) -> None:
    agent = await env.agent(on_failure={"mode": "fixed", "value": "safe"})
    await env.router.stop()
    # The state that a crash leaves: one running row and two queued rows.
    await _insert(env, agent, "a" * 32, "was running")
    await env.h.db.run(lambda c: router_store.mark_running(c, "a" * 32, 1))
    await _insert(env, agent, "b" * 32, "queued 1")
    await _insert(env, agent, "c" * 32, "queued 2")

    seen: list[InvocationResult] = []
    router = turns_router(env.turns)
    router.add_result_listener(seen.append)
    env.router = router
    await router.start(env.ctx)
    await wait_until(lambda: len(seen) == 3)

    by_id = {r.invocation_id: r for r in seen}
    crashed = by_id["a" * 32]
    assert (crashed.status, crashed.path, crashed.result) == (
        "fallback",
        "fallback",
        "safe",
    )
    assert crashed.fallback_reason == "app_restart"
    assert [c.turn.data["text"] for c in env.turns.calls] == ["queued 1", "queued 2"]
    assert by_id["b" * 32].result == "queued 1"
    assert (await env.row("a" * 32))["status"] == "fallback"
    assert (await env.row("c" * 32))["status"] == "ok"


async def test_stop_fails_running_and_keeps_queued(env: Env) -> None:
    agent = await env.agent(on_failure={"mode": "no_change"})
    env.turns.gated = True
    running = await env.router.submit(req(agent, "a"))
    queued = await env.router.submit(req(agent, "b"))
    await started(env.turns, 1)
    await env.router.stop()

    stopped = await running.result()
    assert (stopped.status, stopped.fallback_reason) == ("fallback", "app_stopped")
    assert env.turns.calls[0].cancelled
    assert (await queued.result()).error_code == "not_running"
    assert (await env.row(queued.invocation_id))["status"] == "queued"

    env.turns.gated = False
    seen: list[InvocationResult] = []
    router = turns_router(env.turns)
    router.add_result_listener(seen.append)
    env.router = router
    await router.start(env.ctx)
    await wait_until(lambda: len(seen) == 1)
    assert seen[0].invocation_id == queued.invocation_id
    assert seen[0].result == "b"


# ------------------------------------------- AC6: records, cost and retries


async def test_every_invocation_records_path_result_and_versions(env: Env) -> None:
    agent = await env.agent()
    result = await env.router.invoke(req(agent, "hello", caller={"automation": "x"}))
    row = await env.row(result.invocation_id)
    assert row["status"] == "ok"
    assert row["path"] == "agent_turn"
    assert row["result"] == "hello"
    assert row["agent_version"] == 1
    assert row["rule_id"] is None
    assert row["cost_pusd"] == 0
    assert row["request"]["caller"] == {"automation": "x"}
    assert row["started_at"] is not None
    assert row["finished_at"] is not None
    data = result.to_data()
    assert data["path"] == "agent_turn"
    assert data["cost_usd"] == 0.0


PRICES = {"openai:chat": {"input": 1.0, "output": 2.0}}


@dataclass
class Flaky:
    """A FunctionModel that fails ``failures`` times with HTTP 503."""

    failures: int
    calls: int = 0

    def model(self) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            self.calls += 1
            if self.calls <= self.failures:
                raise ModelHTTPError(503, "chat", body="unavailable")
            return ModelResponse(
                parts=[TextPart("warm enough")],
                usage=RequestUsage(input_tokens=1000, output_tokens=100),
            )

        return FunctionModel(respond, model_name="chat")


async def _provider_calls(env: Env) -> list[dict[str, Any]]:
    def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute("SELECT * FROM provider_calls ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    return await env.h.db.run(run)


def test_retryable_errors() -> None:
    assert retryable(ModelHTTPError(503, "m"))
    assert retryable(ModelHTTPError(429, "m"))
    assert not retryable(ModelHTTPError(400, "m"))
    assert not retryable(ModelHTTPError(401, "m"))
    assert retryable(ProviderHTTPError("down"))
    assert not retryable(ProviderHTTPError("bad", status=400))
    assert not retryable(BudgetExceededError("spent", "agent"))
    assert not retryable(ValueError("x"))
    assert RetryPolicy(base_delay=1, max_delay=3).delay(5) == 3


async def test_router_refuses_before_start(tmp_path: Path) -> None:
    router = turns_router(FakeTurns())
    with pytest.raises(RouterNotRunningError):
        await router.submit(InvocationRequest("a" * 32, "invoke"))


def test_request_validation_and_json() -> None:
    with pytest.raises(ValueError, match="unknown invocation source"):
        InvocationRequest("a" * 32, "nope")
    with pytest.raises(ValueError, match="conversation ID"):
        InvocationRequest("a" * 32, "assist")
    request = InvocationRequest(
        "a" * 32,
        "ai_task",
        text="t",
        data={"k": 1},
        result_schema={"type": "object"},
        caller={"task_name": "n"},
    )
    assert InvocationRequest.from_json(request.to_json()) == request
