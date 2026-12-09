"""The guardrails of the core at runtime (task-51.4, ADR 2026-11-22).

The tests prove that the app, not the agent, enforces each guardrail, and
that an attempt past a limit never reaches the provider or the store:

- the model check of the providers component (TASK-157: a model that the
  app does not know never reaches the provider);
- the model calls per invocation, in ``Meter.call``;
- the handler chain depth, in the rule stage;
- the pipeline changes per day, in the pipeline store;

``test_guardrails_rollback.py`` tests the automatic rollback.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.guardrails.runtime import (
    GuardrailError,
    current_guard,
    guarded,
)
from hagent_app.pipeline import store as pipeline_store
from hagent_app.pipeline.rules import AgentStateStores, RuleEngine, RuleStore
from hagent_app.providers import BudgetExceededError, DecisionModel, DecisionRequest
from hagent_app.providers.allowed_models import (
    ModelNotAllowedError,
    ModelUnknownError,
)
from hagent_app.providers.retry import RetryPolicy, retryable
from hagent_app.router import InvocationRequest
from hagent_app.router import store as router_store
from hagent_app.router.rules import RuleOutcome, RuleRequest
from hagent_app.storage import transaction
from hagent_app.tools import ToolContext, ToolExecutor
from helpers.agents import definition
from helpers.fake_providers import QUESTIONS, VALUES, Reply, route
from helpers.providers_env import ProvidersEnv
from helpers.tools import Harness, harness

StartEnv = Callable[..., Awaitable[ProvidersEnv]]
LUNA = {"provider": "openai", "model": "gpt-6-luna"}


def _core(**changes: Any) -> AgentDefinition:
    return AgentDefinition.from_json(json.dumps(definition(**changes)))


def _request(provider: str, model: str) -> DecisionRequest:
    return DecisionRequest(DecisionModel(provider, model), VALUES, QUESTIONS)  # type: ignore[arg-type]


async def _rows(env: ProvidersEnv) -> tuple[int, int]:
    """The provider call records and the open reservations."""
    return len(await env.calls()), await env.reservations()


# ------------------------------------------------------------ model check


async def test_an_unknown_model_never_reaches_the_provider(
    providers_env: StartEnv,
) -> None:
    """TASK-157: the app refuses a model that it does not know before the
    request, in a handler and outside it."""
    env = await providers_env()
    env.fake.reply(route("openai", "/decisions"), Reply("decision-openai"))
    with guarded("a1", _core()), pytest.raises(ModelUnknownError) as err:
        await env.component.decisions.decide(
            _request("openai", "gpt-6-other"), agent_id="a1"
        )
    assert err.value.code == "model_unknown"
    with pytest.raises(ModelUnknownError):
        await env.component.decisions.decide(
            _request("openrouter", "vendor/unpriced"), agent_id="a1"
        )
    assert env.fake.seen == []
    assert await _rows(env) == (0, 0)
    # A known decision model goes through.
    with guarded("a1", _core()):
        await env.component.decisions.decide(
            _request("openai", "gpt-6-luna"), agent_id="a1"
        )
    assert len(env.fake.seen) == 1


class _OnlyOpenAI:
    """Settings whose list of allowed models has the OpenAI models only."""

    def allowed_models(self) -> tuple[str, ...]:
        return ("openai/*",)

    kind = "pipeline"

    def for_agent(self, _agent_id: str) -> _OnlyOpenAI:
        return self

    def harness(self, _kind: str) -> _OnlyOpenAI:
        return self

    def decision_models(self, _base: object = None) -> list[dict[str, str]]:
        return []


@pytest.mark.parametrize(
    ("provider", "model", "error", "settings"),
    [
        ("openai", "gpt-no-such-model", ModelUnknownError, None),
        ("openrouter", "vendor/nothing", ModelUnknownError, None),
        ("openrouter", "openai/gpt-5-mini", ModelNotAllowedError, _OnlyOpenAI()),
    ],
)
async def test_a_refused_chat_model_is_never_built(
    providers_env: StartEnv,
    provider: str,
    model: str,
    error: type[Exception],
    settings: Any,
) -> None:
    """TASK-157: each chat model of an agent (the chat model, a model
    handler, self.ask_model, a job model, a sub-agent model) comes from
    ``chat_model``. A refused model fails there, before any request."""
    env = await providers_env()
    if settings is not None:
        env.component._settings = settings
    with pytest.raises(error):
        env.component.chat_model(provider, model, agent_id="a1")  # type: ignore[arg-type]
    assert env.fake.seen == []
    assert await _rows(env) == (0, 0)


# ------------------------------------------------- model calls per invocation


async def test_the_model_calls_of_one_invocation_are_limited(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    env.fake.reply(route("openai", "/decisions"), Reply("decision-openai"))
    core = _core(guardrails__max_model_calls=2)
    with guarded("a1", core) as guard:
        for _ in range(2):
            await env.component.decisions.decide(
                _request("openai", "gpt-6-luna"), agent_id="a1"
            )
        with pytest.raises(GuardrailError) as err:
            await env.component.decisions.decide(
                _request("openai", "gpt-6-luna"), agent_id="a1"
            )
    assert err.value.code == "model_call_limit"
    assert guard.model_calls == 2
    assert len(env.fake.seen) == 2
    assert (await _rows(env))[0] == 2
    # The retry policy never retries a refused call.
    assert not retryable(err.value)
    # A backtest guard checks the allowlist but counts nothing.
    with guarded("a1", core, count_calls=False) as guard:
        for _ in range(3):
            await env.component.decisions.decide(
                _request("openai", "gpt-6-luna"), agent_id="a1"
            )
    assert guard.model_calls == 0


async def test_no_model_call_limit_is_the_default_and_the_budget_still_applies(
    providers_env: StartEnv,
) -> None:
    """task-52: ``max_model_calls`` is ``None`` by default. The guard sets no
    limit for one invocation, but the model check and the daily budget
    still refuse a call before the provider gets it."""
    env = await providers_env()
    env.fake.reply(route("openai", "/decisions"), Reply("decision-openai"))
    core = _core()
    assert core.guardrails.max_model_calls is None
    with guarded("a1", core) as guard:
        # More calls than the highest limit (200) that the core can set.
        for _ in range(201):
            await env.component.decisions.decide(
                _request("openai", "gpt-6-luna"), agent_id="a1"
            )
        assert guard.model_calls == 201
        with pytest.raises(ModelUnknownError):
            await env.component.decisions.decide(
                _request("openai", "gpt-6-other"), agent_id="a1"
            )
    assert len(env.fake.seen) == 201
    env.component.meter.set_agent_budgets({"a1": 0})
    with guarded("a1", core), pytest.raises(BudgetExceededError):
        await env.component.decisions.decide(
            _request("openai", "gpt-6-luna"), agent_id="a1"
        )
    assert len(env.fake.seen) == 201


async def test_a_nested_guard_of_the_same_agent_keeps_the_counter() -> None:
    """A backtest step inside the handler stage cannot reset the count."""
    core = _core(guardrails__max_model_calls=5)
    with guarded("a1", core) as outer:
        outer.model_calls = 4
        with guarded("a1", core, count_calls=False) as inner:
            assert inner is outer
            assert current_guard.get() is outer
        with guarded("a2", core, count_calls=False) as other:
            assert other is not outer
            assert current_guard.get() is other
        assert current_guard.get() is outer
    assert current_guard.get() is None


async def test_embeddings_in_a_handler_are_not_handler_model_calls(
    providers_env: StartEnv,
) -> None:
    """Knowledge search in a rule context embeds the query with the model of
    the settings. The guard does not refuse it."""
    env = await providers_env()
    env.fake.reply(route("openai", "/embeddings"), Reply("embeddings-openai"))
    core = _core(guardrails__max_model_calls=0)
    with guarded("a1", core):
        await env.component.embeddings.embed(
            "openai", "text-embedding-3-small", ["a", "b"], agent_id="a1", dimensions=8
        )
    assert len(env.fake.seen) == 1


# ----------------------------------------------------------- rule stage


class FakeDecisions:
    def __init__(self) -> None:
        self.requests: list[DecisionRequest] = []
        self.error: Exception | None = None

    async def decide(self, request: DecisionRequest, *, agent_id: str | None) -> Any:
        self.requests.append(request)
        assert self.error is not None
        raise self.error


async def _no_sleep(_delay: float) -> None:
    return None


@dataclass
class RuleEnv:
    h: Harness
    executor: ToolExecutor
    engine: RuleEngine
    decisions: FakeDecisions
    count: int = 0

    async def call(self, agent: Agent, tool: str, args: Mapping[str, Any]) -> Any:
        result = await self.executor.execute(
            ToolContext(agent, invocation_id="inv-tool"), tool, args
        )
        assert result.ok, (result.error_code, result.error)
        return result.data

    async def rule(self, agent: Agent, name: str, **parts: Any) -> str:
        spec = {
            "name": name,
            "match": "{{ true }}",
            "action": {"type": "template", "template": name},
            **parts,
        }
        created = await self.call(agent, "self.create", {"kind": "rule", "spec": spec})
        await self.call(
            agent,
            "self.set_enabled",
            {"kind": "rule", "item_id": created["id"], "enabled": True},
        )
        return str(created["id"])

    async def invoke(self, agent: Agent) -> RuleOutcome:
        self.count += 1
        invocation_id = f"inv-{self.count}"
        request = InvocationRequest(agent.id, "invoke")
        await self.h.db.run(
            lambda c: router_store.insert(c, invocation_id, request, status="running")
        )
        current = await self.h.agents.get(agent.id)
        return await self.engine.try_rules(
            RuleRequest(invocation_id, current, request, {})
        )


@pytest.fixture
async def rule_env(tmp_path: Path) -> AsyncIterator[RuleEnv]:
    async with harness(tmp_path) as h:
        store = RuleStore()
        store.bind(h.db)
        executor = ToolExecutor(
            replace(h.executor.env, agent_state=AgentStateStores({"rule": store})),
            h.audit,
        )
        decisions = FakeDecisions()
        engine = RuleEngine(
            store,
            h.db,
            lambda: executor,
            lambda: decisions,
            retry=RetryPolicy(attempts=3, base_delay=0),
            sleep=_no_sleep,
        )
        yield RuleEnv(h, executor, engine, decisions)


async def test_the_chain_stops_at_the_depth_limit(rule_env: RuleEnv) -> None:
    agent = await rule_env.h.agent(tools__self=True, guardrails__max_chain_depth=2)
    decline = {"action": {"type": "template", "template": "decline"}}
    first = await rule_env.rule(agent, "a", **decline)
    second = await rule_env.rule(agent, "b", **decline)
    third = await rule_env.rule(agent, "c")
    await rule_env.rule(agent, "d")
    outcome = await rule_env.invoke(agent)
    assert not outcome.answered
    assert [(s.handler_id, s.outcome) for s in outcome.chain] == [
        (first, "declined"),
        (second, "declined"),
        (third, "skipped"),
    ]
    assert "max_chain_depth" in (outcome.chain[-1].reason or "")
    # The skipped handler never ran: its statistics stay empty.
    stats = await rule_env.engine._store.rule_stats(agent.id, third)
    assert stats["versions"][0]["matched"] == 0


async def test_handlers_that_do_not_match_do_not_count_for_the_depth(
    rule_env: RuleEnv,
) -> None:
    agent = await rule_env.h.agent(tools__self=True, guardrails__max_chain_depth=1)
    for name in ("x", "y", "z"):
        await rule_env.rule(agent, name, match="{{ false }}")
    await rule_env.rule(agent, "answer")
    outcome = await rule_env.invoke(agent)
    assert (outcome.answered, outcome.result) == (True, "answer")


async def test_a_refused_decision_call_is_a_rule_failure_with_the_reason(
    rule_env: RuleEnv,
) -> None:
    agent = await rule_env.h.agent(tools__self=True, decision_model=LUNA)
    rule_env.decisions.error = GuardrailError("model_call_limit", "too many calls")
    await rule_env.rule(
        agent,
        "ask",
        action={
            "type": "decision",
            "questions": [{"type": "yes_no", "name": "cold", "text": "Cold?"}],
        },
    )
    outcome = await rule_env.invoke(agent)
    assert (outcome.answered, outcome.reason) == (False, "rule_error")
    assert "guardrail model_call_limit" in (outcome.detail or "")
    # No retry of a refused call.
    assert len(rule_env.decisions.requests) == 1


# ----------------------------------------------------- the router sets it


class GuardProbe:
    """A rule stage that records the guard that the router set."""

    def __init__(self) -> None:
        self.seen: list[Any] = []

    async def try_rules(self, request: RuleRequest) -> RuleOutcome:
        self.seen.append(current_guard.get())
        return RuleOutcome(answered=False, reason="no_rule_matched")


async def test_the_router_guards_the_handlers_but_not_the_fallback_turn(
    tmp_path: Path,
) -> None:
    from hagent_app.app import AppContext  # noqa: PLC0415
    from hagent_app.config import Config  # noqa: PLC0415
    from hagent_app.pipeline.turns import TurnResult  # noqa: PLC0415
    from hagent_app.router import RouterComponent  # noqa: PLC0415

    seen_in_turn: list[Any] = []

    class Turns:
        history = None

        async def run_turn(self, agent: Agent, turn: Any, **_: Any) -> TurnResult:
            seen_in_turn.append(current_guard.get())
            return TurnResult(turn_id="t1", status="ok", result="done")

    async with harness(tmp_path) as h:
        config = Config(ha_url=h.ha.url, ha_token=h.ha.token, data_dir=tmp_path)
        ctx = AppContext(config, h.db, h.client, h.states, "test")
        probe = GuardProbe()
        router = RouterComponent(Turns(), rules=probe)  # type: ignore[arg-type]
        await router.start(ctx)
        try:
            agent = await h.agent(guardrails__max_model_calls=3)
            result = await router.invoke(InvocationRequest(agent.id, "invoke"))
        finally:
            await router.stop()
    assert result.path == "agent_turn"
    [guard] = probe.seen
    assert guard is not None
    assert guard.agent_id == agent.id
    assert guard.definition.guardrails.max_model_calls == 3
    assert seen_in_turn == [None]


async def test_a_handler_stage_error_is_a_failed_step(tmp_path: Path) -> None:
    """The trace, the fallback and the automatic rollback see it."""
    from hagent_app.app import AppContext  # noqa: PLC0415
    from hagent_app.config import Config  # noqa: PLC0415
    from hagent_app.pipeline.turns import TurnResult  # noqa: PLC0415
    from hagent_app.router import RouterComponent  # noqa: PLC0415

    class Broken:
        async def try_rules(self, request: RuleRequest) -> RuleOutcome:
            msg = "boom"
            raise RuntimeError(msg)

    class Turns:
        history = None

        async def run_turn(self, agent: Agent, turn: Any, **_: Any) -> TurnResult:
            return TurnResult(turn_id="t1", status="ok", result="done")

    async with harness(tmp_path) as h:
        config = Config(ha_url=h.ha.url, ha_token=h.ha.token, data_dir=tmp_path)
        ctx = AppContext(config, h.db, h.client, h.states, "test")
        router = RouterComponent(Turns(), rules=Broken())  # type: ignore[arg-type]
        await router.start(ctx)
        try:
            agent = await h.agent()
            result = await router.invoke(InvocationRequest(agent.id, "invoke"))
            row = await h.db.run(lambda c: router_store.get(c, result.invocation_id))
        finally:
            await router.stop()
    assert row is not None
    [step] = row["handler_chain"]
    assert (step["handler_id"], step["outcome"]) == ("handler_stage", "failed")
    assert "RuntimeError" in step["reason"]


# ------------------------------------------------- pipeline changes per day


async def test_pipeline_changes_per_day_are_limited(rule_env: RuleEnv) -> None:
    agent = await rule_env.h.agent(
        tools__self=True, guardrails__max_pipeline_changes_per_day=2
    )
    spec = {
        "name": "a",
        "match": "{{ true }}",
        "action": {"type": "template", "template": "a"},
    }
    await rule_env.call(agent, "self.create", {"kind": "rule", "spec": spec})
    created = await rule_env.call(
        agent, "self.create", {"kind": "rule", "spec": {**spec, "name": "b"}}
    )
    refused = await rule_env.executor.execute(
        ToolContext(agent, invocation_id="inv-tool"),
        "self.create",
        {"kind": "rule", "spec": {**spec, "name": "c"}},
    )
    assert refused.error_code == "change_limit"
    assert "max_pipeline_changes_per_day" in (refused.error or "")

    def rules(conn: Any) -> list[str]:
        rows = conn.execute(
            "SELECT json_extract(v.spec, '$.name') FROM rules r JOIN rule_versions v"
            " ON v.rule_id = r.id AND v.version = r.current_version"
            " WHERE r.agent_id = ? ORDER BY r.position",
            (agent.id,),
        ).fetchall()
        return [r[0] for r in rows]

    # The refused change left no rule and no version behind.
    assert await rule_env.h.db.run(rules) == ["a", "b"]
    version, _ = await rule_env.h.db.run(lambda c: pipeline_store.current(c, agent.id))
    assert version == 2
    # Every agent change counts, not only new rules.
    refused = await rule_env.executor.execute(
        ToolContext(agent, invocation_id="inv-tool"),
        "self.set_rule_state",
        {"rule_id": created["id"], "state": "off"},
    )
    assert refused.error_code == "change_limit"

    # The user and the app are not limited.
    def user_change(conn: Any) -> int:
        with transaction(conn):
            return int(
                pipeline_store.rollback(
                    conn, agent.id, 1, reason="user", author="user"
                )["version"]
            )

    assert await rule_env.h.db.run(user_change) == 3


async def test_old_changes_leave_the_window(rule_env: RuleEnv) -> None:
    agent = await rule_env.h.agent(
        tools__self=True, guardrails__max_pipeline_changes_per_day=1
    )
    spec = {
        "name": "a",
        "match": "{{ true }}",
        "action": {"type": "template", "template": "a"},
    }
    await rule_env.call(agent, "self.create", {"kind": "rule", "spec": spec})
    await rule_env.h.db.run(
        lambda c: c.execute(
            "UPDATE pipeline_versions SET created_at = '2020-01-01T00:00:00+00:00'"
            " WHERE agent_id = ?",
            (agent.id,),
        )
    )
    await rule_env.call(
        agent, "self.create", {"kind": "rule", "spec": {**spec, "name": "b"}}
    )


async def test_a_change_limit_of_zero_refuses_every_agent_change(
    rule_env: RuleEnv,
) -> None:
    agent = await rule_env.h.agent(
        tools__self=True, guardrails__max_pipeline_changes_per_day=0
    )
    spec = {
        "name": "a",
        "match": "{{ true }}",
        "action": {"type": "template", "template": "a"},
    }
    refused = await rule_env.executor.execute(
        ToolContext(agent, invocation_id="inv-tool"),
        "self.create",
        {"kind": "rule", "spec": spec},
    )
    assert refused.error_code == "change_limit"
