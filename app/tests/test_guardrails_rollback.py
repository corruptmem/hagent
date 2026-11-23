"""The automatic pipeline rollback (task-51.4, ADR 2026-11-22).

The tests write pipeline versions with the ``self`` tools and invocation
rows with known outcomes, then run the detection. They prove:

- a rise in failures, cost or fallback invocations after an agent change
  rolls the pipeline back to the last good version, as a new version by
  the app, with an audit record;
- no rollback below the limits, with too few invocations, after a user
  change, after the watch window, or when the core turns it off;
- chat, Assist, review, wake-up, test and dry-run invocations do not count;
- the rollback never restores a model that the current core forbids;
- the next fallback turn gets the reason, once;
- the router result listener starts the detection, and the route lists the
  audit records;
- a manual rollback refuses a version that the current core forbids;
- in the default components, the router guard stops a handler model call
  past ``max_model_calls``.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent, AgentDefinition, AgentsComponent
from hagent_app.app import App, AppContext, default_components
from hagent_app.config import Config
from hagent_app.guardrails import rollback
from hagent_app.guardrails.component import GuardrailsComponent
from hagent_app.http import HttpServer
from hagent_app.pipeline import store as pipeline_store
from hagent_app.pipeline.service import PipelineService
from hagent_app.pipeline.store import PipelineError
from hagent_app.router import InvocationRequest, RouterComponent
from hagent_app.router import store as router_store
from hagent_app.rules import AgentStateStores, RuleStore
from hagent_app.tools import ToolContext, ToolExecutor, ToolsComponent
from hagent_app.turns import TurnInput, TurnResult
from helpers.fake_ha import FakeHA
from helpers.home import populate
from helpers.tools import Harness, harness, set_decision_model
from helpers.wait import wait_until

LUNA = {"provider": "openai", "model": "gpt-6-luna"}
OLD = "2020-01-01T00:00:00+00:00"
FAILED_CHAIN = json.dumps([{"handler_id": "r", "outcome": "failed", "reason": "x"}])


@dataclass
class Env:
    h: Harness
    executor: ToolExecutor
    count: int = 0

    async def call(self, agent: Agent, tool: str, args: Mapping[str, Any]) -> Any:
        current = await self.h.agents.get(agent.id)
        result = await self.executor.execute(
            ToolContext(current, invocation_id="inv-tool"), tool, args
        )
        assert result.ok, (result.error_code, result.error)
        return result.data

    async def agent(self, **changes: Any) -> Agent:
        changes.setdefault("tools__self", True)
        return await self.h.agent(**changes)

    async def rule(self, agent: Agent, name: str) -> str:
        spec = {
            "name": name,
            "match": "{{ true }}",
            "action": {"type": "template", "template": name},
        }
        created = await self.call(agent, "self.create", {"kind": "rule", "spec": spec})
        return str(created["id"])

    async def age_versions(self, agent: Agent) -> None:
        """Make every version of the agent older than its watch window."""
        await self.h.db.run(
            lambda c: c.execute(
                "UPDATE pipeline_versions SET created_at = ? WHERE agent_id = ?",
                (OLD, agent.id),
            )
        )

    async def invocations(  # noqa: PLR0913
        self,
        agent: Agent,
        version: int,
        count: int,
        *,
        failed: int = 0,
        fallback: int = 0,
        cost_usd: float = 0.0,
        source: str = "invoke",
        dry_run: bool = False,
    ) -> None:
        """Add finished invocations of one pipeline version."""

        def run(conn: Any) -> None:
            for i in range(count):
                self.count += 1
                chain = FAILED_CHAIN if i < failed else "[]"
                path = "agent_turn" if i < failed + fallback else "rule"
                conn.execute(
                    "INSERT INTO invocations (id, agent_id, queue_key, source,"
                    " source_key, dry_run, request, created_at, status, path,"
                    " cost_pusd, pipeline_version, handler_chain)"
                    " VALUES (?, ?, ?, ?, ?, ?, '{}', ?, 'ok', ?, ?, ?, ?)",
                    (
                        f"inv-{self.count}",
                        agent.id,
                        agent.id,
                        source,
                        source,
                        int(dry_run),
                        f"2026-01-01T00:00:{self.count:06d}",
                        path,
                        int(cost_usd * 10**12),
                        version,
                        chain,
                    ),
                )

        await self.h.db.run(run)

    async def evaluate(self, agent: Agent, now: datetime | None = None) -> Any:
        return await self.h.db.run(lambda c: rollback.evaluate(c, agent.id, now))

    async def rows(self, agent: Agent) -> list[dict[str, Any]]:
        return await self.h.db.run(lambda c: rollback.list_rollbacks(c, agent.id))

    async def current(self, agent: Agent) -> tuple[int, Any]:
        return await self.h.db.run(lambda c: pipeline_store.current(c, agent.id))

    async def author(self, agent: Agent, version: int) -> str:
        found = await self.h.db.run(
            lambda c: pipeline_store.get_version(c, agent.id, version)
        )
        assert found is not None
        return str(found["author"])


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with harness(tmp_path) as h:
        store = RuleStore()
        store.bind(h.db)
        executor = ToolExecutor(
            replace(h.executor.env, agent_state=AgentStateStores({"rule": store})),
            h.audit,
        )
        yield Env(h, executor)


async def _changed_agent(env: Env, **changes: Any) -> tuple[Agent, str]:
    """An agent with a good version 1 (one rule) and agent versions 2 and 3."""
    agent = await env.agent(**changes)
    rule_id = await env.rule(agent, "a")
    await env.age_versions(agent)
    await env.call(
        agent, "self.set_rule_state", {"rule_id": rule_id, "state": "shadow"}
    )
    await env.rule(agent, "b")
    assert (await env.current(agent))[0] == 3
    return agent, rule_id


# ------------------------------------------------------------- detection


async def test_a_failure_rise_rolls_back_to_the_last_good_version(env: Env) -> None:
    agent, rule_id = await _changed_agent(env)
    await env.invocations(agent, 1, 20)
    await env.invocations(agent, 2, 4, failed=1)
    await env.invocations(agent, 3, 8, failed=6)
    record = await env.evaluate(agent)
    assert record is not None
    assert (record["outcome"], record["target_version"]) == ("rolled_back", 1)
    assert (record["first_version"], record["watched_version"]) == (2, 3)
    assert record["new_version"] == 4
    assert "the failure rate rose from 0% to 58%" in record["reason"]
    assert record["metrics"]["after"]["invocations"] == 12
    assert record["metrics"]["before"]["invocations"] == 20
    # The rollback is a new version by the app, with the content of v1.
    version, config = await env.current(agent)
    assert version == 4
    assert await env.author(agent, 4) == "app"
    [handler] = config.handlers
    assert (handler.rule_id, handler.state) == (rule_id, "draft")
    # The audit record stays, and a second check does nothing.
    assert [r["id"] for r in await env.rows(agent)] == [record["id"]]
    assert await env.evaluate(agent) is None
    assert len(await env.rows(agent)) == 1


async def test_a_second_bad_change_after_a_rollback_is_caught(env: Env) -> None:
    """The baseline leaves out the invocations of the run that the app
    rolled back, so they cannot hide the rise of the next bad change."""
    agent, rule_id = await _changed_agent(env)
    await env.invocations(agent, 1, 20)
    await env.invocations(agent, 3, 12, failed=7)
    first = await env.evaluate(agent)
    assert first is not None
    assert first["new_version"] == 4
    await env.invocations(agent, 4, 15)
    await env.call(
        agent, "self.set_rule_state", {"rule_id": rule_id, "state": "shadow"}
    )
    assert (await env.current(agent))[0] == 5
    # 30% failures: a rise of 30 points over the 35 good invocations. With
    # the bad run in the baseline, the rise would be only 15 points.
    await env.invocations(agent, 5, 10, failed=3)
    second = await env.evaluate(agent)
    assert second is not None
    assert (second["first_version"], second["target_version"]) == (5, 4)
    assert second["metrics"]["before"]["invocations"] == 35
    assert second["metrics"]["before"]["failure_rate"] == 0.0


async def test_no_rollback_when_the_agent_already_undid_the_change(
    env: Env,
) -> None:
    agent, _ = await _changed_agent(env)
    await env.invocations(agent, 1, 10)
    await env.invocations(agent, 3, 10, failed=10)
    # The agent rolls back itself (the service of self.rollback_pipeline).
    service = PipelineService()
    service.bind(env.h.db)
    await service.rollback(agent.id, 1, reason="bad", author="agent")
    assert (await env.current(agent))[0] == 4
    assert await env.author(agent, 4) == "agent"
    assert await env.evaluate(agent) is None
    assert await env.rows(agent) == []


async def test_a_fallback_rise_rolls_back(env: Env) -> None:
    agent, _ = await _changed_agent(env)
    await env.invocations(agent, 1, 10, fallback=1)
    await env.invocations(agent, 3, 10, fallback=6)
    record = await env.evaluate(agent)
    assert record is not None
    assert "went to the fallback rose from 10% to 60%" in record["reason"]
    assert "failure rate" not in record["reason"]


async def test_a_cost_rise_rolls_back(env: Env) -> None:
    agent, _ = await _changed_agent(env)
    await env.invocations(agent, 1, 10, cost_usd=0.001)
    await env.invocations(agent, 3, 10, cost_usd=0.005)
    record = await env.evaluate(agent)
    assert record is not None
    assert "mean cost per invocation rose" in record["reason"]


async def test_no_rollback_below_the_limits(env: Env) -> None:
    agent, _ = await _changed_agent(env)
    await env.invocations(agent, 1, 10, failed=1, cost_usd=0.001)
    # +10 points of failures, x1.5 cost: under the default limits.
    await env.invocations(agent, 3, 10, failed=2, cost_usd=0.0015)
    assert await env.evaluate(agent) is None
    # A large ratio of a tiny cost is below min_cost_increase_usd.
    other, _ = await _changed_agent(env)
    await env.invocations(other, 1, 10, cost_usd=0.0)
    await env.invocations(other, 3, 10, cost_usd=0.0005)
    assert await env.evaluate(other) is None
    assert await env.rows(agent) == []
    assert (await env.current(agent))[0] == 3


async def test_no_rollback_with_too_few_invocations(env: Env) -> None:
    agent, _ = await _changed_agent(env, guardrails__rollback={"min_invocations": 5})
    await env.invocations(agent, 1, 10)
    await env.invocations(agent, 3, 4, failed=4)
    assert await env.evaluate(agent) is None
    await env.invocations(agent, 3, 1, failed=1)
    assert await env.evaluate(agent) is not None


async def test_user_changes_ended_windows_and_a_core_off_switch(env: Env) -> None:
    # A user change is never watched.
    agent, _ = await _changed_agent(env)
    await env.invocations(agent, 1, 10)
    await env.invocations(agent, 3, 10, failed=10)

    def user_change(conn: Any) -> None:
        conn.execute(
            "UPDATE pipeline_versions SET author = 'user' WHERE agent_id = ?"
            " AND version = 3",
            (agent.id,),
        )

    await env.h.db.run(user_change)
    assert await env.evaluate(agent) is None
    # The watch window of the newest change is over.
    later, _ = await _changed_agent(env)
    await env.invocations(later, 1, 10)
    await env.invocations(later, 3, 10, failed=10)
    assert await env.evaluate(later, datetime.now(UTC) + timedelta(days=2)) is None
    # The core turns the rollback off.
    off, _ = await _changed_agent(env, guardrails__rollback={"enabled": False})
    await env.invocations(off, 1, 10)
    await env.invocations(off, 3, 10, failed=10)
    assert await env.evaluate(off) is None


async def test_chat_review_tests_and_dry_runs_do_not_count(env: Env) -> None:
    agent, _ = await _changed_agent(env)
    await env.invocations(agent, 1, 10)
    for source in ("chat", "assist", "review", "test"):
        await env.invocations(agent, 3, 10, fallback=10, source=source)
    await env.invocations(agent, 3, 10, failed=10, dry_run=True)
    assert await env.evaluate(agent) is None
    await env.invocations(agent, 3, 10)
    assert await env.evaluate(agent) is None


async def test_the_rollback_leaves_out_a_model_that_the_core_forbids(
    env: Env,
) -> None:
    agent = await env.agent(decision_model=LUNA)
    # Version 1: the decision model, by the user.
    assert (await env.current(agent))[0] == 1
    await env.age_versions(agent)
    await env.rule(agent, "a")
    await env.invocations(agent, 1, 10)
    await env.invocations(agent, 2, 10, failed=10)
    # The user removes the model from the allowlist.
    data = agent.definition.to_data()
    data["guardrails"]["models"] = []
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    record = await env.evaluate(agent)
    assert record is not None
    assert record["outcome"] == "rolled_back"
    assert "left out settings that the current core forbids" in record["reason"]
    _, config = await env.current(agent)
    assert config.settings.decision_model is None
    assert config.handlers == ()


async def test_a_manual_rollback_refuses_a_version_that_the_core_forbids(
    env: Env,
) -> None:
    agent = await env.agent(decision_model=LUNA)
    await set_decision_model(env.h.db, agent.id, None)
    assert (await env.current(agent))[0] == 2
    data = agent.definition.to_data()
    data["guardrails"]["models"] = []
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    service = PipelineService()
    service.bind(env.h.db)
    for author in ("agent", "user"):
        with pytest.raises(PipelineError) as err:
            await service.rollback(agent.id, 1, reason="back", author=author)
        assert err.value.code == "not_allowed"
    assert (await env.current(agent))[0] == 2


# ------------------------------------------------- notice and the listener


class _History:
    async def get(self, turn_id: str) -> None:
        return None


class Turns:
    """A turn component that records the turn data."""

    history = _History()

    def __init__(self) -> None:
        self.data: list[dict[str, Any]] = []
        self.ok = True

    async def run_turn(self, agent: Agent, turn: TurnInput, **_: Any) -> TurnResult:
        self.data.append(dict(turn.data))
        if not self.ok:
            return TurnResult(
                turn_id="t", status="failed", stop_reason="error", error="boom"
            )
        return TurnResult(turn_id="t", status="ok", result="done")


@dataclass
class Running:
    env: Env
    router: RouterComponent
    guardrails: GuardrailsComponent
    turns: Turns
    changes: list[tuple[str, int]]


@pytest.fixture
async def running(env: Env, tmp_path: Path) -> AsyncIterator[Running]:
    h = env.h
    config = Config(ha_url=h.ha.url, ha_token=h.ha.token, data_dir=tmp_path)
    ctx = AppContext(config, h.db, h.client, h.states, "test")
    turns = Turns()
    router = RouterComponent(turns)
    pipeline = PipelineService()
    pipeline.bind(h.db)
    changes: list[tuple[str, int]] = []
    pipeline.on_change = lambda agent_id, version: changes.append((agent_id, version))
    guardrails = GuardrailsComponent(router, pipeline)
    await router.start(ctx)
    await guardrails.start(ctx)
    try:
        yield Running(env, router, guardrails, turns, changes)
    finally:
        await guardrails.stop()
        await router.stop()


async def test_the_next_fallback_turn_gets_the_reason_once(running: Running) -> None:
    env = running.env
    agent, _ = await _changed_agent(env)
    await env.invocations(agent, 1, 10)
    await env.invocations(agent, 3, 10, failed=10)
    record = await running.guardrails.check(agent.id)
    assert record is not None
    assert running.changes == [(agent.id, 4)]
    # A dry run does not get the notice.
    dry = await running.router.test(agent.id, text="x")
    assert dry.result.path == "agent_turn"
    assert "rollbacks" not in running.turns.data[-1].get("_pipeline", {})
    # A failed turn gets it, but does not use it up.
    running.turns.ok = False
    await running.router.invoke(InvocationRequest(agent.id, "invoke", text="x"))
    assert running.turns.data[-1]["_pipeline"]["rollbacks"][0]["id"] == record["id"]
    running.turns.ok = True
    result = await running.router.invoke(
        InvocationRequest(agent.id, "invoke", text="x")
    )
    [notice] = running.turns.data[-1]["_pipeline"]["rollbacks"]
    assert notice["reason"] == record["reason"]
    assert (notice["target_version"], notice["new_version"]) == (1, 4)
    [row] = await env.rows(agent)
    assert row["notified_invocation"] == result.invocation_id
    await running.router.invoke(InvocationRequest(agent.id, "invoke", text="x"))
    assert "rollbacks" not in running.turns.data[-1].get("_pipeline", {})


async def test_a_router_result_starts_the_detection(running: Running) -> None:
    env = running.env
    agent, _ = await _changed_agent(env)
    await env.invocations(agent, 1, 10)
    await env.invocations(agent, 3, 9, failed=9)
    # The router records one more failed invocation of the changed pipeline.
    running.turns.ok = False
    result = await running.router.invoke(
        InvocationRequest(agent.id, "invoke", text="x")
    )
    row = await env.h.db.run(lambda c: router_store.get(c, result.invocation_id))
    assert row is not None
    assert row["pipeline_version"] == 3
    await wait_until(lambda: running.changes != [])
    [record] = await env.rows(agent)
    assert record["outcome"] == "rolled_back"
    assert running.changes == [(agent.id, 4)]


async def test_the_route_lists_the_audit_records(running: Running) -> None:
    env = running.env
    agent, _ = await _changed_agent(env)
    await env.invocations(agent, 1, 10)
    await env.invocations(agent, 3, 10, failed=10)
    await running.guardrails.check(agent.id)
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(running.guardrails.routes())
    async with TestClient(TestServer(http.make_app())) as client:
        resp = await client.get(f"/api/agents/{agent.id}/pipeline/rollbacks")
        assert resp.status == 200
        [row] = (await resp.json())["rollbacks"]
        assert row["outcome"] == "rolled_back"
        assert row["metrics"]["after"]["failure_rate"] == 1.0
        assert row["notified_at"] is None
        resp = await client.get(f"/api/agents/{'0' * 32}/pipeline/rollbacks")
        assert resp.status == 404
        resp = await client.get(f"/api/agents/{agent.id}/pipeline/rollbacks?limit=0")
        assert resp.status == 400


# --------------------------------------------- the wired router guard


async def test_the_wired_router_limits_handler_model_calls(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    populate(fake_ha)
    config = Config(
        ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path, port=0
    )
    components = default_components()
    app = App(config, components)
    await app.start()
    try:
        tools = next(c for c in components if isinstance(c, ToolsComponent))
        router = next(c for c in components if isinstance(c, RouterComponent))
        service = next(
            c for c in components if isinstance(c, AgentsComponent)
        ).service()
        data = {
            "name": "Heating",
            "instructions": "Keep warm.",
            "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
            "tools": {"self": True},
            "guardrails": {"models": [LUNA], "max_model_calls": 0},
        }
        agent = await service.create(AgentDefinition.from_json(json.dumps(data)))

        async def call(tool: str, args: dict[str, Any]) -> Any:
            current = await service.get(agent.id)
            result = await tools.executor().execute(
                ToolContext(current, invocation_id="inv-tool"), tool, args
            )
            assert result.ok, (result.error_code, result.error)
            return result.data

        await call(
            "self.set_pipeline_settings", {"decision_model": LUNA, "reason": "r"}
        )
        spec = {
            "name": "ask",
            "match": "{{ true }}",
            "action": {
                "type": "decision",
                "questions": [{"type": "yes_no", "name": "cold", "text": "Cold?"}],
            },
        }
        created = await call("self.create", {"kind": "rule", "spec": spec})
        await call(
            "self.set_enabled",
            {"kind": "rule", "item_id": created["id"], "enabled": True},
        )
        result = await router.invoke(InvocationRequest(agent.id, "invoke"))
        row = await app_db(app).run(lambda c: router_store.get(c, result.invocation_id))
        assert row is not None
        [step] = row["handler_chain"]
        assert step["outcome"] == "failed"
        assert "guardrail model_call_limit" in step["reason"]
        calls = await app_db(app).run(
            lambda c: c.execute(
                "SELECT COUNT(*) FROM provider_calls WHERE call_type = 'decision'"
            ).fetchone()[0]
        )
        assert calls == 0
    finally:
        await app.stop()


def app_db(app: App) -> Any:
    ctx = app.ctx
    assert ctx is not None
    return ctx.db


async def test_manage_changes_do_not_count_toward_the_change_limit(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """The limit counts the agent's own changes (author agent). Another
    agent changes the pipeline through the manage tools under approval
    (author agent:<ID>): those changes do not count."""
    populate(fake_ha)
    config = Config(
        ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path, port=0
    )
    components = default_components()
    app = App(config, components)
    await app.start()
    try:
        tools = next(c for c in components if isinstance(c, ToolsComponent))
        service = next(
            c for c in components if isinstance(c, AgentsComponent)
        ).service()

        def core(name: str, **extra: Any) -> AgentDefinition:
            data = {
                "name": name,
                "instructions": "Work.",
                "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
                **extra,
            }
            return AgentDefinition.from_json(json.dumps(data))

        target = await service.create(
            core("Target", guardrails={"max_pipeline_changes_per_day": 1})
        )
        admin = await service.create(core("Admin", tools={"manage": True}))
        spec = {
            "name": "a",
            "match": "{{ true }}",
            "action": {"type": "template", "template": "a"},
        }

        async def create(name: str) -> Any:
            return await tools.executor().execute(
                ToolContext(admin, invocation_id="inv-tool"),
                "manage.create_agent_item",
                {"agent_id": target.id, "kind": "rule", "spec": {**spec, "name": name}},
            )

        for name in ("a", "b", "c"):
            result = await create(name)
            assert result.ok, result.error
        rules = await app_db(app).run(
            lambda c: c.execute(
                "SELECT COUNT(*) FROM rules WHERE agent_id = ?", (target.id,)
            ).fetchone()[0]
        )
        assert rules == 3
    finally:
        await app.stop()
