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
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)


def _chain(reason: str) -> str:
    return json.dumps([{"handler_id": "r", "outcome": "failed", "reason": reason}])


@dataclass
class Env:
    h: Harness
    executor: ToolExecutor
    now: datetime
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

    async def made(self, agent: Agent, times: Mapping[int, datetime]) -> None:
        """Set the creation time of pipeline versions."""

        def run(conn: Any) -> None:
            for version, when in times.items():
                conn.execute(
                    "UPDATE pipeline_versions SET created_at = ?"
                    " WHERE agent_id = ? AND version = ?",
                    (when.isoformat(), agent.id, version),
                )

        await self.h.db.run(run)

    async def invocations(  # noqa: PLR0913
        self,
        agent: Agent,
        version: int,
        count: int,
        *,
        at: datetime,
        failed: int = 0,
        fallback: int = 0,
        cost_usd: float = 0.0,
        source: str = "invoke",
        dry_run: bool = False,
        reason: str = "match: bad template",
        fallback_reason: str | None = None,
        path: str | None = None,
        request: str = "{}",
    ) -> None:
        """Add finished invocations of one pipeline version, from ``at`` on."""

        def run(conn: Any) -> None:
            for i in range(count):
                self.count += 1
                chain = _chain(reason) if i < failed else "[]"
                way = path or ("agent_turn" if i < failed + fallback else "rule")
                conn.execute(
                    "INSERT INTO invocations (id, agent_id, queue_key, source,"
                    " source_key, dry_run, request, created_at, status, path,"
                    " fallback_reason, cost_pusd, pipeline_version, handler_chain)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        f"inv-{self.count}",
                        agent.id,
                        agent.id,
                        source,
                        source,
                        int(dry_run),
                        request,
                        (at + timedelta(seconds=i)).isoformat(),
                        "fallback" if way == "fallback" else "ok",
                        way,
                        fallback_reason,
                        int(cost_usd * 10**12),
                        version,
                        chain,
                    ),
                )

        await self.h.db.run(run)

    async def evaluate(self, agent: Agent, now: datetime | None = None) -> Any:
        when = now or self.now
        return await self.h.db.run(lambda c: rollback.evaluate(c, agent.id, when))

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
        yield Env(h, executor, datetime.now(UTC))


async def _changed_agent(env: Env, **changes: Any) -> tuple[Agent, str]:
    """An agent with a good version 1 (one rule, 10 days old, by the user)
    and agent versions 2 and 3 (12 hours old, inside the one-day window)."""
    agent = await env.agent(**changes)
    rule_id = await env.rule(agent, "a")
    await env.call(
        agent, "self.set_rule_state", {"rule_id": rule_id, "state": "shadow"}
    )
    await env.rule(agent, "b")
    assert (await env.current(agent))[0] == 3
    now = env.now
    await env.made(agent, {1: now - 10 * DAY, 2: now - 12 * HOUR, 3: now - 12 * HOUR})

    def by_user(conn: Any) -> None:
        conn.execute(
            "UPDATE pipeline_versions SET author = 'user' WHERE agent_id = ?"
            " AND version = 1",
            (agent.id,),
        )

    await env.h.db.run(by_user)
    return agent, rule_id


async def _good(env: Env, agent: Agent, version: int = 1, count: int = 40) -> None:
    await env.invocations(agent, version, count, at=env.now - 5 * DAY)


async def _after(env: Env, agent: Agent, version: int, count: int, **kw: Any) -> None:
    await env.invocations(agent, version, count, at=env.now - 6 * HOUR, **kw)


# ------------------------------------------------------------- detection


async def test_a_failure_rise_rolls_back_to_the_last_good_version(env: Env) -> None:
    agent, rule_id = await _changed_agent(env)
    await _good(env, agent)
    await _after(env, agent, 3, 30, failed=18)
    record = await env.evaluate(agent)
    assert record is not None
    assert (record["outcome"], record["target_version"]) == ("rolled_back", 1)
    # Version 2 had no invocations: it is not good, so the rollback reverts
    # versions 2 and 3.
    assert (record["first_version"], record["watched_version"]) == (2, 3)
    assert record["new_version"] == 4
    assert "in version 3 the failure rate rose from 0% to 60%" in record["reason"]
    assert record["metrics"]["after"]["invocations"] == 30
    assert record["metrics"]["before"]["invocations"] == 40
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


async def test_the_rollback_goes_back_only_to_before_the_first_bad_version(
    env: Env,
) -> None:
    agent, _ = await _changed_agent(env)
    await env.made(agent, {2: env.now - 20 * HOUR})
    await _good(env, agent)
    await env.invocations(agent, 2, 30, at=env.now - 18 * HOUR)
    await _after(env, agent, 3, 30, failed=20)
    record = await env.evaluate(agent)
    assert record is not None
    assert (record["target_version"], record["first_version"]) == (2, 3)


async def test_a_bad_change_after_a_long_good_run_is_not_diluted(env: Env) -> None:
    """Many good invocations of an earlier watched version do not hide the
    newest bad change: each version is checked on its own invocations."""
    agent, _ = await _changed_agent(env)
    await env.made(agent, {2: env.now - 20 * HOUR})
    await _good(env, agent, 1, 40)
    await env.invocations(agent, 2, 500, at=env.now - 19 * HOUR)
    await _after(env, agent, 3, 30, failed=15)
    record = await env.evaluate(agent)
    assert record is not None
    assert (record["target_version"], record["watched_version"]) == (2, 3)


async def test_the_version_limit_never_turns_the_check_off(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the row limit runs out, the oldest row read counts as good."""
    agent, rule_id = await _changed_agent(env)
    for state in ("off", "shadow"):
        await env.call(
            agent, "self.set_rule_state", {"rule_id": rule_id, "state": state}
        )
    await env.rule(agent, "c")
    assert (await env.current(agent))[0] == 6
    recent = env.now - 12 * HOUR
    await env.made(agent, dict.fromkeys(range(2, 7), recent))
    await env.invocations(agent, 4, 40, at=env.now - 11 * HOUR)
    await _after(env, agent, 6, 30, failed=20)
    monkeypatch.setattr(rollback, "VERSION_LIMIT", 3)
    record = await env.evaluate(agent)
    assert record is not None
    assert (record["target_version"], record["watched_version"]) == (4, 6)


async def test_a_second_bad_change_after_a_rollback_is_caught(env: Env) -> None:
    """The baseline leaves out the invocations of the run that the app
    rolled back, so they cannot hide the rise of the next bad change."""
    agent, rule_id = await _changed_agent(env)
    await _good(env, agent)
    await _after(env, agent, 3, 30, failed=18)
    first = await env.evaluate(agent)
    assert first is not None
    assert first["new_version"] == 4
    await env.invocations(agent, 4, 40, at=env.now - 5 * HOUR)
    await env.call(
        agent, "self.set_rule_state", {"rule_id": rule_id, "state": "shadow"}
    )
    assert (await env.current(agent))[0] == 5
    later = env.now + DAY
    await env.made(agent, {4: env.now - 5 * HOUR, 5: later - 12 * HOUR})
    await env.invocations(agent, 5, 30, at=later - 6 * HOUR, failed=15)
    # With the bad run in the baseline, the lower bound of the rise would
    # stay under the limit.
    second = await env.evaluate(agent, later)
    assert second is not None
    assert (second["first_version"], second["target_version"]) == (5, 4)
    assert second["metrics"]["before"]["invocations"] == 80
    assert second["metrics"]["before"]["failure_rate"] == 0.0


async def test_no_rollback_when_the_agent_already_undid_the_change(
    env: Env,
) -> None:
    agent, _ = await _changed_agent(env)
    await _good(env, agent)
    await _after(env, agent, 3, 30, failed=30)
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
    await env.invocations(agent, 1, 40, at=env.now - 5 * DAY, fallback=4)
    await _after(env, agent, 3, 30, fallback=21)
    record = await env.evaluate(agent)
    assert record is not None
    assert "went to the fallback rose from 10% to 70%" in record["reason"]
    assert "failure rate" not in record["reason"]


async def test_a_cost_rise_rolls_back(env: Env) -> None:
    agent, _ = await _changed_agent(env)
    await env.invocations(agent, 1, 40, at=env.now - 5 * DAY, cost_usd=0.001)
    await _after(env, agent, 3, 30, cost_usd=0.005)
    record = await env.evaluate(agent)
    assert record is not None
    assert "mean cost per invocation rose" in record["reason"]


async def test_no_rollback_below_the_limits(env: Env) -> None:
    agent, _ = await _changed_agent(env)
    await env.invocations(agent, 1, 40, at=env.now - 5 * DAY, cost_usd=0.001)
    await _after(env, agent, 3, 30, failed=3, cost_usd=0.0015)
    assert await env.evaluate(agent) is None
    # A large ratio of a tiny cost is below min_cost_increase_usd.
    other, _ = await _changed_agent(env)
    await _good(env, other)
    await _after(env, other, 3, 30, cost_usd=0.0005)
    assert await env.evaluate(other) is None
    assert await env.rows(agent) == []
    assert (await env.current(agent))[0] == 3


async def test_normal_variance_in_small_samples_does_not_roll_back(
    env: Env,
) -> None:
    """3 of 40 before and 9 of 30 after is a rise of 22.5 points, over the
    limit of 20, but the lower confidence bound is far below it."""
    agent, _ = await _changed_agent(env)
    await env.invocations(agent, 1, 40, at=env.now - 5 * DAY, failed=3)
    await _after(env, agent, 3, 30, failed=9)
    assert await env.evaluate(agent) is None


async def test_no_rollback_with_too_few_invocations(env: Env) -> None:
    agent, _ = await _changed_agent(env)
    await _good(env, agent)
    await _after(env, agent, 3, 29, failed=29)
    assert await env.evaluate(agent) is None
    await _after(env, agent, 3, 1, failed=1)
    assert await env.evaluate(agent) is not None


async def test_no_rollback_before_a_quarter_of_the_window(env: Env) -> None:
    agent, _ = await _changed_agent(env)
    await env.made(agent, {2: env.now - HOUR, 3: env.now - HOUR})
    await _good(env, agent)
    await env.invocations(agent, 3, 30, at=env.now - HOUR, failed=30)
    assert await env.evaluate(agent) is None
    assert await env.evaluate(agent, env.now + 6 * HOUR) is not None


async def test_budget_and_provider_outages_do_not_roll_back(env: Env) -> None:
    agent, _ = await _changed_agent(env)
    await _good(env, agent)
    # The budget is spent: decisions fail, and the fallback cannot run.
    await _after(
        env,
        agent,
        3,
        30,
        failed=30,
        reason="the decision request failed: BudgetExceededError",
        path="fallback",
        fallback_reason="budget",
    )
    # The provider is down: the same with an unreachable provider.
    await _after(
        env,
        agent,
        3,
        30,
        failed=30,
        reason="internal error (ProviderHTTPError); the app log has the detail",
        path="fallback",
        fallback_reason="provider_unreachable",
    )
    assert await env.evaluate(agent) is None
    # A handler that fails for a provider reason, while a later handler
    # answers, is no pipeline failure either.
    await _after(
        env,
        agent,
        3,
        30,
        failed=30,
        reason="internal error (ModelHTTPError); the app log has the detail",
        path="rule",
    )
    assert await env.evaluate(agent) is None
    assert await env.rows(agent) == []


async def test_a_low_traffic_version_stays_watched_after_the_window(
    env: Env,
) -> None:
    agent, _ = await _changed_agent(env)
    await env.made(agent, {2: env.now - 3 * DAY, 3: env.now - 3 * DAY})
    await _good(env, agent, count=40)
    await env.invocations(agent, 3, 10, at=env.now - 2 * DAY, failed=10)
    # Older than the window, but too few invocations: still watched.
    assert await env.evaluate(agent) is None
    await env.invocations(agent, 3, 20, at=env.now - DAY, failed=20)
    record = await env.evaluate(agent)
    assert record is not None
    assert record["target_version"] == 1


async def test_a_first_model_cost_from_zero_needs_the_absolute_limit(
    env: Env,
) -> None:
    """A rule-only agent (mean cost 0) that adds a model handler: no ratio,
    the mean cost must pass max_new_cost_usd (USD 0.01)."""
    agent, _ = await _changed_agent(env)
    await _good(env, agent)
    await _after(env, agent, 3, 30, cost_usd=0.005)
    assert await env.evaluate(agent) is None
    other, _ = await _changed_agent(env)
    await _good(env, other)
    await _after(env, other, 3, 30, cost_usd=0.02)
    record = await env.evaluate(other)
    assert record is not None
    assert "from 0 to 0.020000 USD" in record["reason"]


async def test_an_unknown_price_is_not_a_pipeline_failure(env: Env) -> None:
    agent, _ = await _changed_agent(env)
    await _good(env, agent)
    await _after(
        env,
        agent,
        3,
        30,
        failed=30,
        path="rule",
        reason="guardrail price_unknown: openai/x has a price limit, but its "
        "price is not known",
    )
    assert await env.evaluate(agent) is None


async def test_a_person_approved_manage_change_is_never_rolled_back(
    env: Env,
) -> None:
    agent, _ = await _changed_agent(env)
    await _good(env, agent)
    await _after(env, agent, 3, 30, failed=30)

    def manage_change(conn: Any) -> None:
        conn.execute(
            "UPDATE pipeline_versions SET author = ? WHERE agent_id = ?"
            " AND version = 3",
            (f"agent:{'a' * 32}", agent.id),
        )

    await env.h.db.run(manage_change)
    assert await env.evaluate(agent) is None


async def test_user_changes_ended_windows_and_a_core_off_switch(env: Env) -> None:
    # A user change is never watched.
    agent, _ = await _changed_agent(env)
    await _good(env, agent)
    await _after(env, agent, 3, 30, failed=30)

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
    await _good(env, later)
    await _after(env, later, 3, 30, failed=30)
    assert await env.evaluate(later, env.now + 2 * DAY) is None
    # The core turns the rollback off.
    off, _ = await _changed_agent(env, guardrails__rollback={"enabled": False})
    await _good(env, off)
    await _after(env, off, 3, 30, failed=30)
    assert await env.evaluate(off) is None


async def test_chat_review_tests_and_dry_runs_do_not_count(env: Env) -> None:
    agent, _ = await _changed_agent(env)
    await _good(env, agent)
    for source in ("chat", "assist", "review", "test"):
        await _after(env, agent, 3, 30, fallback=30, source=source)
    await _after(env, agent, 3, 30, failed=30, dry_run=True)
    assert await env.evaluate(agent) is None
    await _after(env, agent, 3, 30)
    assert await env.evaluate(agent) is None


REVIEW_REQUEST = json.dumps({"data": {"review": {"reason": "manual"}}})
SCHEDULE_REVIEW = json.dumps({"data": {"review": {"reason": "schedule"}}})


async def test_app_reviews_count_for_failures_but_not_for_cost(env: Env) -> None:
    """Task-59: a manual or instruction-change review is not a pipeline cost.

    A rule-only agent (mean cost 0) gets expensive reviews from the app
    that no handler answers. They do not count in the mean cost, so no
    false cost rollback follows. A forged ``data.review`` of another source
    counts fully.
    """
    agent, _ = await _changed_agent(env)
    await _good(env, agent)
    await _after(env, agent, 3, 30)
    await _after(
        env,
        agent,
        3,
        5,
        path="agent_turn",
        cost_usd=0.5,
        source="system",
        request=REVIEW_REQUEST,
    )
    assert await env.evaluate(agent) is None
    forged, _ = await _changed_agent(env)
    await _good(env, forged)
    await _after(env, forged, 3, 30)
    await _after(
        env, forged, 3, 5, path="agent_turn", cost_usd=0.5, request=REVIEW_REQUEST
    )
    record = await env.evaluate(forged)
    assert record is not None
    assert "mean cost per invocation rose" in record["reason"]
    # The failures of a handler on app reviews count.
    failing, _ = await _changed_agent(env)
    await _good(env, failing)
    await _after(
        env, failing, 3, 30, failed=18, source="system", request=REVIEW_REQUEST
    )
    record = await env.evaluate(failing)
    assert record is not None
    assert "failure rate rose" in record["reason"]


async def test_schedule_reviews_count_fully(env: Env) -> None:
    """The agent chooses ``review: true`` and the cadence, so it cannot hide
    a broken handler or its cost behind it."""
    agent, _ = await _changed_agent(env)
    await _good(env, agent)
    await _after(
        env, agent, 3, 30, failed=18, source="schedule", request=SCHEDULE_REVIEW
    )
    record = await env.evaluate(agent)
    assert record is not None
    assert "failure rate rose" in record["reason"]
    costly, _ = await _changed_agent(env)
    await _good(env, costly)
    await _after(env, costly, 3, 30)
    await _after(
        env,
        costly,
        3,
        5,
        path="agent_turn",
        cost_usd=0.5,
        source="schedule",
        request=SCHEDULE_REVIEW,
    )
    record = await env.evaluate(costly)
    assert record is not None
    assert "mean cost per invocation rose" in record["reason"]


async def test_the_rollback_leaves_out_a_model_that_the_core_forbids(
    env: Env,
) -> None:
    agent = await env.agent(decision_model=LUNA)
    # Version 1: the decision model, by the user.
    assert (await env.current(agent))[0] == 1
    await env.rule(agent, "a")
    await env.made(agent, {1: env.now - 10 * DAY, 2: env.now - 12 * HOUR})
    await _good(env, agent)
    await _after(env, agent, 2, 30, failed=30)
    # The user removes the model from the allowlist.
    data = agent.definition.to_data()
    data["guardrails"]["models"] = []
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    record = await env.evaluate(agent)
    assert record is not None
    assert record["outcome"] == "rolled_back"
    assert "left out what the current core forbids" in record["reason"]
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
    await _good(env, agent)
    await _after(env, agent, 3, 30, failed=30)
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
    await _good(env, agent)
    await _after(env, agent, 3, 29, fallback=29)
    # The router records one more invocation of the changed pipeline that
    # goes to the fallback (a failed turn): the 30th.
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
    await _good(env, agent)
    await _after(env, agent, 3, 30, failed=30)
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


async def test_manage_changes_on_its_own_agent_count_toward_the_limit(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """An agent cannot pass its daily limit through its manage item tools
    on itself (author agent:<its own ID>)."""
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
        data = {
            "name": "Self",
            "instructions": "Work.",
            "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
            "tools": {"manage": True},
            "guardrails": {"max_pipeline_changes_per_day": 1},
        }
        agent = await service.create(AgentDefinition.from_json(json.dumps(data)))
        spec = {
            "name": "a",
            "match": "{{ true }}",
            "action": {"type": "template", "template": "a"},
        }

        async def create(name: str) -> Any:
            return await tools.executor().execute(
                ToolContext(agent, invocation_id="inv-tool"),
                "manage.create_agent_item",
                {"agent_id": agent.id, "kind": "rule", "spec": {**spec, "name": name}},
            )

        first = await create("a")
        assert first.ok, first.error
        second = await create("b")
        assert second.error_code == "change_limit"
    finally:
        await app.stop()
