"""Tests of the compaction before the prompt cache expires (TASK-99).

``code/precompaction.py`` holds the cost model and the timing. The wake
service (``Waker.check_cache_expiry``) starts a compaction only for an idle
agent, and the conversation runner (``ConversationRunner.cache_plan`` and
``compact_before_expiry``) runs it with the agent of a turn. The tests use a
fake clock and fake models: no test sleeps or calls a provider.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition, ModelRef
from hagent_app.agents.models import Agent
from hagent_app.code.compaction_steps import STEPS_FILE
from hagent_app.code.context import AUTO_COMPACTION_FRACTION, FALLBACK_CONTEXT_WINDOW
from hagent_app.code.conversation import (
    _SHAPE_EXCLUDED,
    _SHAPE_FIELDS,
    ConversationRunner,
    _TurnShapes,
    run_id,
)
from hagent_app.code.history import NEW_CONVERSATION
from hagent_app.code.precompaction import (
    EVENT,
    LATEST,
    META_CACHE,
    RUN_SUFFIX,
    Costs,
    Plan,
    costs,
    decide,
    due_window,
    in_window,
)
from hagent_app.code.transcript import TranscriptReader, refusal_notes
from hagent_app.code.waker import TurnOutcome
from hagent_app.code.wakes import Wake
from hagent_app.providers.cache import CacheTable
from hagent_app.providers.chat import MeteredModel, RequestShape
from hagent_app.providers.config import ConfigKeySource, ProvidersConfig
from hagent_app.providers.meter import Meter
from hagent_app.providers.prices import PriceTable, TokenUsage
from hagent_app.repos import brain
from helpers.code import PLAIN_CAPABILITIES
from helpers.reset_check import reset_pairing  # noqa: F401 - the check of each reset (TASK-207)
from pydantic_ai.messages import (
    CompactionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
)
from pydantic_ai.models import ModelRequestParameters, StreamedResponse
from pydantic_ai.models import function as function_model
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage
from pydantic_ai_harness.compaction import estimate_context_tokens
from test_code_conversation import Rig, _text, _write_goal, rig
from test_code_wakes import START, Env, env

__all__ = ["env", "rig"]

LUNA = ("openai", "gpt-5.6-luna")
# The automatic compaction target of a model with the fallback window.
TARGET = int(FALLBACK_CONTEXT_WINDOW * AUTO_COMPACTION_FRACTION)


# ------------------------------------------------------------ cost model


def _luna_costs(
    context: int, writes: int = 100_000, target: int | None = None
) -> Costs:
    table = CacheTable()
    entry = table.entry(*LUNA)
    use = table.resolve(*LUNA, None)
    assert use is not None
    return costs(
        PriceTable(),
        *LUNA,
        cache=use,
        entry=entry,
        context=context,
        turn_writes=writes,
        target=target,
    )


def test_the_cost_model_compacts_a_large_history_only() -> None:
    """AC1: on the OpenAI 30 minute default, a compaction pays from about
    25,000 tokens on. A small history costs more to compact than to write."""
    small = _luna_costs(10_000)
    assert small.compact > small.nothing
    assert not decide(small, reads_cache=True)
    large = _luna_costs(45_000)
    assert large.compact < large.nothing
    assert decide(large, reads_cache=True)
    # With no cold cache reset, at the target the next turn compacts on a
    # cold cache: more to save.
    full = _luna_costs(TARGET, target=TARGET)
    assert full.nothing - full.compact > large.nothing - large.compact
    # With the cold cache reset (TASK-194, no target), a cold request resets
    # with no model call: ``nothing`` is the full cache write.
    assert _luna_costs(TARGET).nothing == _write_all(TARGET)


def _write_all(context: int) -> Decimal:
    """The price of a cache write of ``context`` tokens on luna."""
    return (
        PriceTable()
        .cost(
            *LUNA,
            TokenUsage(input_tokens=context, cache_write_tokens=context),
            CacheTable().resolve(*LUNA, None),
        )
        .usd
    )


def test_the_summary_path_never_compacts_before_the_expiry() -> None:
    """The summary model never reads the conversation cache, so its timing
    saves nothing."""
    assert not decide(_luna_costs(TARGET), reads_cache=False)


def test_the_cost_model_prices_the_longest_lifetime_of_the_form() -> None:
    """AC1: the 12 hour lifetime doubles each cache write of a turn. With
    the cache writes of a live turn, it costs more than a compaction."""
    found = _luna_costs(45_000, writes=290_000)
    assert found.longer_lifetime == "12h"
    assert found.longer is not None
    assert found.longer > found.compact
    # The numbers go into the event as data.
    data = found.to_data()
    assert data["longer_lifetime"] == "12h"
    assert isinstance(data["compact_usd"], float)
    # A form with no longer lifetime has no such option.
    table = CacheTable()
    pro = table.resolve("openai", "gpt-5.5", "24h")
    assert pro is not None
    only = costs(
        PriceTable(),
        "openai",
        "gpt-5.5",
        cache=pro,
        entry=table.entry("openai", "gpt-5.5"),
        context=45_000,
        turn_writes=1000,
    )
    assert only.longer is None


def test_the_compaction_is_due_shortly_before_the_expiry() -> None:
    last = START
    due, expires = due_window(last, timedelta(minutes=30))
    assert expires == START + timedelta(minutes=30)
    assert due == START + timedelta(minutes=27)
    assert not in_window(START + timedelta(minutes=26), due, expires)
    assert in_window(START + timedelta(minutes=28), due, expires)
    assert not in_window(expires - LATEST + timedelta(seconds=1), due, expires)
    # A short window: a third of it.
    due, expires = due_window(last, timedelta(minutes=5))
    assert expires - due == timedelta(seconds=100)


# ------------------------------------------------------------ wake service


def _plan(at: datetime, turn_id: int = 1) -> Plan:
    return Plan(
        turn_id=turn_id,
        due=at,
        expires=at + timedelta(minutes=3),
        context=45_000,
        costs=Costs(Decimal("0.02"), Decimal("0.01")),
    )


@dataclass
class Compactor:
    """A fake runner side. ``plans`` gives the plan of each check."""

    plans: list[Plan | None] = field(default_factory=list)
    runs: list[tuple[str, int]] = field(default_factory=list)
    gate: asyncio.Event | None = None

    async def cache_plan(self, agent: Agent) -> Plan | None:
        return self.plans.pop(0) if self.plans else None

    async def compact_before_expiry(self, agent: Agent, plan: Plan) -> str:
        self.runs.append((agent.id, plan.turn_id))
        if self.gate is not None:
            await self.gate.wait()
        return "compacted"


async def _check(env: Env) -> None:
    await env.waker.check_cache_expiry()
    await env.waker.idle()


async def test_an_idle_agent_gets_one_compaction(env: Env) -> None:
    """AC2: idle past the due time, one compaction."""
    agent = await env.agent()
    compactor = Compactor([_plan(env.clock.now)])
    env.waker.compactor = compactor
    await _check(env)
    assert compactor.runs == [(agent.id, 1)]
    # The runner gives no plan for a compacted history: no second one.
    await _check(env)
    assert compactor.runs == [(agent.id, 1)]
    assert {e.action for e in env.events} >= {
        "cache_compaction_started",
        "cache_compaction_ended",
    }


async def test_a_turn_due_before_the_expiry_gets_no_compaction(env: Env) -> None:
    """AC2: a pending wake, or a trigger that fires before the expiry,
    reads the warm cache itself: no compaction."""
    agent = await env.agent()
    compactor = Compactor()
    env.waker.compactor = compactor
    # A pending reason.
    await env.waker.chat(agent.id, {"text": "hi", "invocation_id": "i1"})
    compactor.plans = [_plan(env.clock.now)]
    await _check(env)
    assert compactor.runs == []
    await env.turn()
    # A conversation trigger that fires in 2 minutes, before the expiry in
    # 3 (TASK-160: the scheduler gives its next due time).
    env.clock.now = datetime(2026, 11, 1, 8, 58, tzinfo=UTC)
    env.due[agent.id] = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    compactor.plans = [_plan(env.clock.now)]
    await _check(env)
    assert compactor.runs == []
    # The next fire is after the expiry: the compaction runs.
    env.clock.now = datetime(2026, 11, 1, 9, 20, tzinfo=UTC)
    env.due[agent.id] = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
    compactor.plans = [_plan(env.clock.now)]
    await _check(env)
    assert compactor.runs == [(agent.id, 1)]


async def test_a_running_turn_gets_no_compaction(env: Env) -> None:
    """AC2: never during a turn."""
    agent = await env.agent()
    env.starter.gate = asyncio.Event()
    await env.waker.chat(agent.id, {"text": "hi", "invocation_id": "i1"})
    await env.waker.tick()
    assert env.waker.running(agent.id)
    compactor = Compactor([_plan(env.clock.now)])
    env.waker.compactor = compactor
    await env.waker.check_cache_expiry()
    assert compactor.runs == []
    env.starter.gate.set()
    await env.waker.idle()


async def test_a_spent_budget_gets_no_compaction(env: Env) -> None:
    """AC4: budget spent, no compaction."""
    agent = await env.agent()

    async def nothing_left(_agent_id: str) -> Decimal | None:
        return Decimal(0)

    env.waker.parts.budget_left = nothing_left
    compactor = Compactor([_plan(env.clock.now)])
    env.waker.compactor = compactor
    await _check(env)
    assert compactor.runs == []
    assert agent.id


async def test_a_message_during_the_compaction_starts_its_turn_after_it(
    env: Env,
) -> None:
    """The compaction holds the turn slot: a chat message waits for it and
    then starts its turn."""
    agent = await env.agent()
    compactor = Compactor([_plan(env.clock.now)], gate=asyncio.Event())
    env.waker.compactor = compactor
    await env.waker.check_cache_expiry()
    assert env.waker.running(agent.id)
    await env.waker.chat(agent.id, {"text": "hi", "invocation_id": "i1"})
    await env.waker.tick()
    assert env.starter.turns == []
    compactor.gate.set()  # type: ignore[union-attr]
    await env.waker.idle()
    [(_, wake, _)] = env.starter.turns
    assert wake.kinds() == ["chat"]
    assert isinstance(env.starter.outcome, TurnOutcome)


# ------------------------------------------------------------ runner


CONTEXT = 45_000


def _usage(*_args: Any, **_kwargs: Any) -> RequestUsage:
    return RequestUsage(input_tokens=CONTEXT, output_tokens=100)


@dataclass
class Compactions:
    """What each compaction request of the fake provider got."""

    requests: list[tuple[str, list[str], str | None]] = field(default_factory=list)


# The tool names of each request that a _Luna model got, before the
# function model drops the deferred tools, and whether it had output tools.
_SENT: list[tuple[list[str], bool]] = []


class _Luna(FunctionModel):
    """A function model that compacts on demand, as the OpenAI Responses
    API does, and reports the context of a large history. It records the
    tools of each request as the model gets them (``_SENT``)."""

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: Any,
        model_request_parameters: ModelRequestParameters,
        run_context: Any = None,
    ) -> AsyncIterator[StreamedResponse]:
        params = model_request_parameters
        _SENT.append(
            (sorted(t.name for t in params.function_tools), bool(params.output_tools))
        )
        async with super().request_stream(
            messages, model_settings, model_request_parameters, run_context
        ) as stream:
            yield stream


def _install(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> Compactions:
    """Give the rig a metered luna model that compacts on demand."""
    seen = Compactions()
    _SENT.clear()
    script = rig.script
    config = ProvidersConfig()
    meter = Meter(rig.h.db, config, PriceTable(), ConfigKeySource(config))
    table = CacheTable()

    async def compact(
        self: Any, request_context: Any, *, instructions: str | None = None
    ) -> ModelResponse:
        request = next(
            m for m in reversed(request_context.messages) if isinstance(m, ModelRequest)
        )
        tools = sorted(
            t.name for t in request_context.model_request_parameters.function_tools
        )
        seen.requests.append((request.instructions or "", tools, instructions))
        return ModelResponse(
            parts=[CompactionPart(content="the turns so far", provider_name="test")],
            usage=RequestUsage(input_tokens=CONTEXT, output_tokens=500),
        )

    def model_for(ref: Any, agent_id: str, /, *, cache_lifetime: Any = None) -> Any:
        script.refs.append((ref.model, agent_id))
        inner = _Luna(
            script._answer,
            stream_function=script._stream,
            model_name=LUNA[1],
            profile={"supports_compaction_on_demand": True},
        )
        return MeteredModel(
            inner,
            meter,
            provider="openai",
            agent_id=agent_id,
            max_output_tokens=200,
            cache=table.resolve(*LUNA, cache_lifetime),
        )

    monkeypatch.setattr(_Luna, "compact_messages", compact)
    monkeypatch.setattr(function_model, "_estimate_usage", _usage)
    rig.runner.parts.model_for = model_for
    return seen


def _caps(**on: bool) -> dict[str, bool]:
    return PLAIN_CAPABILITIES | {"native_compaction": True} | on


async def _clock_at(rig: Rig, agent: Agent, after: timedelta) -> datetime:
    """Set the clock of the runner to ``after`` past the newest answer."""
    from hagent_app.code.refusal import last_answer_at  # noqa: PLC0415

    history = await rig.runner.history(agent.id)
    last = last_answer_at(history.messages)
    assert last is not None
    at = last + after
    rig.runner.parts.now = lambda: at
    return at


async def test_the_runner_compacts_once_with_the_request_of_the_turn(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC2, AC3: the compaction request has the instructions and the tools
    of the turn, so it reads its cache. The next turn continues from the
    compacted history. An event and a chat note show it, and only once."""
    seen = _install(rig, monkeypatch)
    agent = await rig.agent(capabilities=_caps(cache_expiry_compaction=True))
    outcome = await rig.turn(agent)
    assert outcome.ok, outcome.error
    turn_messages, _info = rig.script.requests[-1]
    turn_request = next(
        m for m in reversed(turn_messages) if isinstance(m, ModelRequest)
    )
    turn_tools = _SENT[-1][0]

    # Before the due time (a turn due now would read the warm cache).
    await _clock_at(rig, agent, timedelta(minutes=20))
    assert await rig.runner.cache_plan(agent) is None
    # In the window before the 30 minute default expires.
    await _clock_at(rig, agent, timedelta(minutes=28))
    plan = await rig.runner.cache_plan(agent)
    assert plan is not None
    assert plan.turn_id == 1
    assert plan.context >= CONTEXT
    assert plan.costs.compact < plan.costs.nothing

    action = await rig.runner.compact_before_expiry(agent, plan)
    assert action == "compacted"
    [(instructions, tools, focus)] = seen.requests
    assert instructions == turn_request.instructions
    assert tools == turn_tools
    assert focus is None

    # The step store holds the compaction run with the turn and the flag.
    store = rig.runner.store(agent.id)
    runs = await store.list_runs()
    newest = runs[-1]
    assert newest.run_id == run_id(agent.id, 1) + RUN_SUFFIX
    assert newest.metadata[META_CACHE] == "1"
    # The meter recorded the compaction under that run.
    rows = await rig.h.db.run(
        lambda c: c.execute(
            "SELECT purpose FROM provider_calls WHERE invocation_id = ?",
            (newest.run_id,),
        ).fetchall()
    )
    assert [r[0] for r in rows] == ["code_compaction"]

    # The event and the note of turn 1.
    events = await rig.h.db.run(
        lambda c: c.execute(
            "SELECT detail FROM code_repo_events WHERE kind = ?", (EVENT,)
        ).fetchall()
    )
    [detail] = [json.loads(r[0]) for r in events]
    assert detail["action"] == "compacted"
    assert detail["turn_id"] == 1
    [note] = await rig.h.db.run(lambda c: refusal_notes(c, agent.id, 1))
    assert note["name"] == EVENT
    assert "before its prompt cache expired" in note["text"]

    # Once for each turn.
    assert await rig.runner.cache_plan(agent) is None
    # The brain commit holds the compaction run.
    assert newest.run_id in await rig.repos.brain_runs(agent.id)

    # The compaction run summarizes messages of other runs only, so it
    # stores no steps file (TASK-116).
    history = brain.history_root(rig.tree(agent))
    assert not list(history.glob(f"*/{STEPS_FILE}"))

    # The transcript reads turn 1 from its own run, not the compaction.
    reader = TranscriptReader(rig.h.db, brain.history_root(rig.tree(agent)), agent.id)
    found = await reader.runs()
    assert found[1].run_id == run_id(agent.id, 1)

    # The next turn continues from the compacted history.
    outcome = await rig.turn(agent)
    assert outcome.ok, outcome.error
    messages, _info = rig.script.requests[-1]
    assert any(
        isinstance(p, CompactionPart)
        for m in messages
        if isinstance(m, ModelResponse)
        for p in m.parts
    )


async def test_the_compaction_uses_the_model_of_a_chosen_turn(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-161: a turn that ran on the model choice of a chat message
    warmed the cache of that model. The plan and the compaction use that
    model, not the chat model of the definition."""
    _install(rig, monkeypatch)
    agent = await rig.agent(capabilities=_caps(cache_expiry_compaction=True))
    choice = {"provider": "openai", "model": "big-model", "reasoning_effort": "high"}
    wake = Wake()
    wake.add_chat(
        {"invocation_id": "inv-1", "text": "hi", "at": "2026-12-05T10:00:00"}
        | {"model": choice}
    )
    outcome = await rig.turn(agent, wake)
    assert outcome.ok, outcome.error
    await _clock_at(rig, agent, timedelta(minutes=28))
    plan = await rig.runner.cache_plan(agent)
    assert plan is not None
    assert plan.model == choice
    rig.script.refs.clear()
    assert await rig.runner.compact_before_expiry(agent, plan) == "compacted"
    models = {model for model, _ in rig.script.refs}
    assert "big-model" in models
    assert agent.definition.models.chat.model not in models


async def test_a_turn_on_the_definition_model_plans_with_no_choice(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn with no choice: the plan uses the chat model of the
    definition."""
    _install(rig, monkeypatch)
    agent = await rig.agent(capabilities=_caps(cache_expiry_compaction=True))
    assert (await rig.turn(agent)).ok
    await _clock_at(rig, agent, timedelta(minutes=28))
    plan = await rig.runner.cache_plan(agent)
    assert plan is not None
    assert plan.model is None


async def test_the_setting_turns_the_compaction_off(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC3: ``capabilities.cache_expiry_compaction`` false: no plan."""
    _install(rig, monkeypatch)
    agent = await rig.agent(capabilities=_caps(cache_expiry_compaction=False))
    assert (await rig.turn(agent)).ok
    await _clock_at(rig, agent, timedelta(minutes=28))
    assert await rig.runner.cache_plan(agent) is None


@pytest.mark.parametrize("cold", [True, False])
async def test_the_plan_prices_a_cold_compaction_only_with_no_cold_reset(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, cold: bool
) -> None:
    """TASK-194 review S1: with the cold cache reset on, the next turn
    resets on a cold cache, so ``nothing`` is the full cache write. With
    the setting off, a context at the target makes the next turn compact on
    a cold cache, and the plan prices that compaction."""
    _install(rig, monkeypatch)
    # A target below the context of the fake provider (CONTEXT).
    limit = CONTEXT - 5000
    monkeypatch.setattr(ConversationRunner, "_limit", lambda *_a: limit)
    agent = await rig.agent(
        capabilities=_caps(cache_expiry_compaction=True, cold_cache_reset=cold)
    )
    assert (await rig.turn(agent)).ok
    await _clock_at(rig, agent, timedelta(minutes=28))
    plan = await rig.runner.cache_plan(agent)
    assert plan is not None
    assert plan.context >= limit
    if cold:
        assert plan.costs.nothing == _write_all(plan.context)
    else:
        expected = _luna_costs(plan.context, target=limit).nothing
        assert plan.costs.nothing == expected
        assert expected > _write_all(plan.context)


async def test_a_model_without_provider_compaction_gets_no_plan(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The summary path does not read the cache: no plan."""
    _install(rig, monkeypatch)
    agent = await rig.agent(
        capabilities=_caps(cache_expiry_compaction=True, native_compaction=False)
    )
    assert (await rig.turn(agent)).ok
    await _clock_at(rig, agent, timedelta(minutes=28))
    assert await rig.runner.cache_plan(agent) is None


async def test_a_plain_model_gets_no_plan(rig: Rig) -> None:
    """A model with no known cache lifetime: no plan."""
    rig.script.reply = lambda _m, _i: _text("done")
    agent = await rig.agent(capabilities=_caps(cache_expiry_compaction=True))
    assert (await rig.turn(agent)).ok
    await _clock_at(rig, agent, timedelta(minutes=28))
    assert await rig.runner.cache_plan(agent) is None


async def test_the_compaction_runs_with_each_capability_on(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default definition (each capability on, as on the live agents):
    the compaction-only run still compacts, with the instructions and the
    tools of the turn, deferred tools included."""
    seen = _install(rig, monkeypatch)
    # Each capability on: refine_output is off by default (TASK-114).
    agent = await rig.agent(capabilities={"refine_output": True})
    assert all(agent.definition.capabilities.model_dump().values())
    _write_goal(rig, agent, status="done")
    outcome = await rig.turn(agent)
    assert outcome.ok, outcome.error
    turn_messages, _info = next(
        (m, i) for m, i in reversed(rig.script.requests) if not i.output_tools
    )
    turn_request = next(
        m for m in reversed(turn_messages) if isinstance(m, ModelRequest)
    )
    turn_tools = next(tools for tools, output in reversed(_SENT) if not output)
    await _clock_at(rig, agent, timedelta(minutes=28))
    plan = await rig.runner.cache_plan(agent)
    assert plan is not None
    assert await rig.runner.compact_before_expiry(agent, plan) == "compacted"
    [(instructions, tools, _focus)] = seen.requests
    assert instructions == turn_request.instructions
    assert tools == turn_tools


async def test_a_compaction_with_no_stored_snapshot_fails(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the step store holds no complete snapshot of the compaction,
    the next turn would continue from the old history: the event says
    ``failed``, not ``compacted``."""
    _install(rig, monkeypatch)
    agent = await rig.agent(capabilities=_caps(cache_expiry_compaction=True))
    assert (await rig.turn(agent)).ok
    await _clock_at(rig, agent, timedelta(minutes=28))
    plan = await rig.runner.cache_plan(agent)
    assert plan is not None
    old = await rig.runner._newest_complete(agent.id)

    async def stale(_agent_id: str, *, warn: bool = False) -> Any:
        return old

    monkeypatch.setattr(rig.runner, "_newest_complete", stale)
    assert await rig.runner.compact_before_expiry(agent, plan) == "failed"
    events = await rig.h.db.run(
        lambda c: c.execute(
            "SELECT detail FROM code_repo_events WHERE kind = ?", (EVENT,)
        ).fetchall()
    )
    [detail] = [json.loads(r[0]) for r in events]
    assert detail["action"] == "failed"
    assert "no complete snapshot" in detail["error"]


async def test_an_app_stop_during_a_compaction_starts_no_turn(env: Env) -> None:
    """Review S1: ``close`` cancels a compaction, and a chat message that
    waits for it starts no turn after the stop."""
    agent = await env.agent()
    compactor = Compactor([_plan(env.clock.now)], gate=asyncio.Event())
    env.waker.compactor = compactor
    await env.waker.check_cache_expiry()
    assert env.waker.running(agent.id)
    await env.waker.chat(agent.id, {"text": "hi", "invocation_id": "i1"})
    await env.waker.close()
    # Wait for each task that the cancel left, as the turn would.
    await env.waker.idle()
    assert env.starter.turns == []
    assert not env.waker.running(agent.id)


async def test_a_new_conversation_drops_the_cached_plan(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review S2: a plan read before a new conversation (TASK-88) does not
    survive it, and a compaction of a plan from before it does nothing."""
    _install(rig, monkeypatch)
    agent = await rig.agent(capabilities=_caps(cache_expiry_compaction=True))
    assert (await rig.turn(agent)).ok
    # A check before the window caches the newest run.
    await _clock_at(rig, agent, timedelta(minutes=10))
    assert await rig.runner.cache_plan(agent) is None
    await _clock_at(rig, agent, timedelta(minutes=28))
    plan = await rig.runner.cache_plan(agent)
    assert plan is not None
    # The operator starts a new conversation after turn 1. The rig runs its
    # turns without turn rows, so the test records the event itself.
    now = rig.runner.parts.now().isoformat()
    await rig.h.db.run(
        lambda c: c.execute(
            "INSERT INTO code_repo_events (agent_id, kind, path, detail, "
            "created_at) VALUES (?, ?, ?, ?, ?)",
            (
                agent.id,
                NEW_CONVERSATION,
                ".hagent/history",
                json.dumps({"after_turn": 1}),
                now,
            ),
        )
    )
    assert await rig.runner.cache_plan(agent) is None
    # A plan taken before the new conversation: no compaction, no event.
    assert await rig.runner.compact_before_expiry(agent, plan) == "skipped"
    events = await rig.h.db.run(
        lambda c: c.execute(
            "SELECT COUNT(*) FROM code_repo_events WHERE kind = ?", (EVENT,)
        ).fetchone()[0]
    )
    assert events == 0
    runs = await rig.runner.store(agent.id).list_runs()
    assert not any(META_CACHE in r.metadata for r in runs)


# ------------------------------------------- budget check (TASK-164)


def _budgeted(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The models of ``_install`` with the daily budget ``budget[0]`` for
    the agent of each model. Each model has the name, and so the price, of
    its reference (TASK-164, review S2)."""
    _install(rig, monkeypatch)
    model_for = rig.runner.parts.model_for
    budget = [10.0]

    def built(ref: Any, agent_id: str, /, **kw: Any) -> Any:
        model = model_for(ref, agent_id, **kw)
        assert isinstance(model, MeteredModel)
        assert isinstance(model.wrapped, FunctionModel)
        model.wrapped._model_name = ref.model
        model.meter.set_agent_budgets({agent_id: budget[0]})
        return model

    rig.runner.parts.model_for = built
    return budget


_LUNA_MODELS = {"chat": {"provider": LUNA[0], "model": LUNA[1]}}
_MINI = {"provider": "openai", "model": "gpt-4o-mini", "reasoning_effort": None}


def _needed(conn: Any) -> int:
    return int(conn.execute("SELECT needed_pusd FROM budget_holds").fetchone()[0])


def _kept(rig: Rig, agent: Agent, kind: str = "turn") -> RequestShape:
    found = getattr(rig.runner._shapes[agent.id], kind)
    assert found is not None
    shape = found.shape
    assert isinstance(shape, RequestShape)
    return shape


async def _next_messages(rig: Rig, agent: Agent) -> list[ModelMessage]:
    """The history of the next turn, then the turn prompt of the kept
    turn request."""
    history = list((await rig.runner.history(agent.id)).messages)
    prompt = _kept(rig, agent).prompt()
    assert prompt is not None
    return [*history, prompt]


def _model(rig: Rig, agent: Agent, model: dict[str, Any]) -> MeteredModel:
    built = rig.runner.parts.model_for(
        ModelRef.model_validate(model),
        agent.id,
        cache_lifetime=agent.definition.models.cache_lifetime,
    )
    assert isinstance(built, MeteredModel)
    return built


async def test_each_turn_keeps_the_shape_of_its_first_request(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-164, review B1 and S3: the meter refuses the first request of
    a turn. The runner keeps its shape, and the estimate of the next call
    is the refused amount: the history is the same. A turn that ends ok
    (also an operator turn: it runs the same turn) keeps its own shape, so
    the estimate stays known. An agent with no turn since the app start
    has no estimate."""
    budget = _budgeted(rig, monkeypatch)
    budget[0] = 0.000_001
    agent = await rig.agent()
    other = await rig.agent(name="other")
    outcome = await rig.turn(agent)
    assert outcome.held, outcome.error
    estimate = await rig.runner.next_call_pusd(agent)
    assert estimate is not None
    assert estimate == await rig.h.db.run(_needed)
    assert await rig.runner.next_call_pusd(other) is None
    budget[0] = 10.0
    outcome = await rig.turn(agent)
    assert outcome.ok, outcome.error
    after = await rig.runner.next_call_pusd(agent)
    assert after is not None
    assert after == _kept(rig, agent).pusd(await _next_messages(rig, agent))
    # A deleted agent: the runner forgets the shapes.
    rig.runner.forget(agent.id)
    assert await rig.runner.next_call_pusd(agent) is None


async def test_the_estimate_prices_the_model_of_the_next_turn(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review S2: the next turn uses the model of its chat message, or the
    model of the definition. The estimate reprices the kept request with
    that model, in both directions."""
    _budgeted(rig, monkeypatch)
    agent = await rig.agent(models=_LUNA_MODELS)
    assert (await rig.turn(agent)).ok
    messages = await _next_messages(rig, agent)
    own = await rig.runner.next_call_pusd(agent)
    assert own == _kept(rig, agent).pusd(messages)
    mini = await rig.runner.next_call_pusd(agent, _MINI)
    assert mini == _kept(rig, agent).pusd(messages, _model(rig, agent, _MINI))
    assert mini != own
    # A turn on the model of a chat message, then a check for a turn on
    # the model of the definition.
    wake = Wake()
    wake.add_chat({"text": "hello", "model": _MINI})
    assert (await rig.turn(agent, wake)).ok
    shape = _kept(rig, agent)
    assert shape.model.wrapped.model_name == _MINI["model"]
    messages = await _next_messages(rig, agent)
    luna = {"provider": LUNA[0], "model": LUNA[1], "reasoning_effort": None}
    back = await rig.runner.next_call_pusd(agent)
    assert back == shape.pusd(messages, _model(rig, agent, luna))
    assert back != shape.pusd(messages)
    assert await rig.runner.next_call_pusd(agent, _MINI) == shape.pusd(messages)


async def test_a_definition_change_drops_the_shape(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review S2: a change of the model, the settings, the tools or the
    instructions of the definition drops the kept shapes. A change of the
    budget does not."""
    _budgeted(rig, monkeypatch)
    agent = await rig.agent(models=_LUNA_MODELS)
    assert (await rig.turn(agent)).ok
    budget = agent.definition.model_copy(
        update={"budget": agent.definition.budget.model_copy()}
    )
    assert (
        await rig.runner.next_call_pusd(replace(agent, definition=budget)) is not None
    )
    changed = agent.definition.model_copy(update={"operator_instructions": "Other."})
    assert await rig.runner.next_call_pusd(replace(agent, definition=changed)) is None
    assert await rig.runner.next_call_pusd(agent) is None


async def test_a_refused_compaction_summary_gives_an_estimate(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review S1: the history is above the limit, so the next turn starts
    with a compaction call, and the meter refuses it. The runner keeps the
    compaction shape (the first request of the turn) and the turn shape of
    the turn before. The estimate is the compaction call, then the turn
    request with the compacted history (input capped at the limit): the
    meter settles the compaction call before the turn request reserves."""
    budget = _budgeted(rig, monkeypatch)
    agent = await rig.agent(models=_LUNA_MODELS, capabilities=_caps())
    large = RequestUsage(input_tokens=TARGET * 2, output_tokens=100)
    monkeypatch.setattr(function_model, "_estimate_usage", lambda *_a, **_k: large)
    assert (await rig.turn(agent)).ok
    turn = _kept(rig, agent)
    budget[0] = 0.000_001
    outcome = await rig.turn(agent)
    assert outcome.held, outcome.error
    summary = _kept(rig, agent, "summary")
    assert summary.purpose == "code_compaction"
    assert _kept(rig, agent) is turn
    history = list((await rig.runner.history(agent.id)).messages)
    messages = await _next_messages(rig, agent)
    limit = rig.runner._limit(agent, rig.runner._chat_model(agent))
    estimate = await rig.runner.next_call_pusd(agent)
    assert estimate == summary.pusd(history) + turn.pusd(
        messages, max_input_tokens=limit
    )
    assert estimate > await rig.h.db.run(_needed)


async def test_a_reset_adds_no_compaction_call_to_the_estimate(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-167: with no provider compaction, the turn compaction is a
    reset with no model call. The history is above the limit, so the next
    turn starts with a reset. The estimate is the turn request alone, with
    its input capped at the limit (errs high: a reset keeps less), and the
    turn keeps no summary shape."""
    budget = _budgeted(rig, monkeypatch)
    agent = await rig.agent(
        models=_LUNA_MODELS, capabilities=_caps(native_compaction=False)
    )
    large = RequestUsage(input_tokens=TARGET * 2, output_tokens=100)
    monkeypatch.setattr(function_model, "_estimate_usage", lambda *_a, **_k: large)
    assert (await rig.turn(agent)).ok
    turn = _kept(rig, agent)
    budget[0] = 0.000_001
    outcome = await rig.turn(agent)
    assert outcome.held, outcome.error
    assert rig.runner._shapes[agent.id].summary is None
    messages = await _next_messages(rig, agent)
    limit = rig.runner._limit(agent, rig.runner._chat_model(agent))
    assert estimate_context_tokens(messages) > limit
    estimate = await rig.runner.next_call_pusd(agent)
    assert estimate == turn.pusd(messages, max_input_tokens=limit)


async def test_with_only_a_summary_shape_the_turn_request_counts(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-review N1: only the refused summary request is known (the first
    turn since the app start began with a compaction). The estimate is the
    summary call plus a plain stand-in turn request: the chat model of the
    next turn with the capped history. So the hold does not clear for the
    summary call alone, only to refuse the turn request after it."""
    budget = _budgeted(rig, monkeypatch)
    agent = await rig.agent(models=_LUNA_MODELS, capabilities=_caps())
    large = RequestUsage(input_tokens=TARGET * 2, output_tokens=100)
    monkeypatch.setattr(function_model, "_estimate_usage", lambda *_a, **_k: large)
    assert (await rig.turn(agent)).ok
    budget[0] = 0.000_001
    assert (await rig.turn(agent)).held
    kept = rig.runner._shapes[agent.id]
    rig.runner._shapes[agent.id] = replace(kept, turn=None)
    summary = _kept(rig, agent, "summary")
    history = list((await rig.runner.history(agent.id)).messages)
    chat = rig.runner._chat_model(agent)
    assert isinstance(chat, MeteredModel)
    limit = rig.runner._limit(agent, chat)
    plain = RequestShape(chat, [], None, ModelRequestParameters(), None, "code_turn")
    estimate = await rig.runner.next_call_pusd(agent)
    assert estimate == summary.pusd(history) + plain.pusd(
        history, max_input_tokens=limit
    )
    assert estimate > summary.pusd(history)


async def test_a_kept_shape_does_not_hold_the_history(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-review S2: the check prices each kept shape with the current
    history. So a kept turn shape holds only its prompt request, and a kept
    summary shape holds no messages."""
    budget = _budgeted(rig, monkeypatch)
    agent = await rig.agent(models=_LUNA_MODELS, capabilities=_caps())
    large = RequestUsage(input_tokens=TARGET * 2, output_tokens=100)
    monkeypatch.setattr(function_model, "_estimate_usage", lambda *_a, **_k: large)
    assert (await rig.turn(agent)).ok
    assert (await rig.turn(agent)).ok
    history = list((await rig.runner.history(agent.id)).messages)
    assert len(history) > 2
    turn = _kept(rig, agent)
    prompt = turn.prompt()
    assert prompt is not None
    assert list(turn.messages) == [prompt]
    budget[0] = 0.000_001
    assert (await rig.turn(agent)).held
    assert list(_kept(rig, agent, "summary").messages) == []


def test_the_shape_key_decides_each_definition_field() -> None:
    """Re-review N4: each field of the definition is either in the shape
    key or deliberately left out. A new field fails this test until it
    joins one of the two sets."""
    fields = set(AgentDefinition.model_fields)
    assert not _SHAPE_FIELDS & _SHAPE_EXCLUDED
    assert fields == _SHAPE_FIELDS | _SHAPE_EXCLUDED


async def test_the_turn_recorder_ignores_another_agent(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-review N5: a task that copied the context of a turn sends a
    request of another agent. The recorder of the turn does not keep it
    and does not count it as the first request."""
    _budgeted(rig, monkeypatch)
    agent = await rig.agent()
    other = await rig.agent(name="other")
    recorder = _TurnShapes(agent.id)
    model = _model(rig, other, _MINI)
    recorder(
        RequestShape(model, [], None, ModelRequestParameters(), None, "code_compaction")
    )
    recorder(RequestShape(model, [], None, ModelRequestParameters(), None, "code_turn"))
    assert (recorder.calls, recorder.turn, recorder.summary) == (0, None, None)
    own = _model(rig, agent, _MINI)
    recorder(
        RequestShape(own, [], None, ModelRequestParameters(), None, "code_compaction")
    )
    assert recorder.summary is not None
