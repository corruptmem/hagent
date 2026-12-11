"""Tests of the rule simulation loop (task-42, design section 10.9).

- Backtest coverage and the values that the match template saw.
- The ``self.test_template`` tool.
- The state ``shadow``: runs next to the agent turn, never answers, never
  writes.
- Rule coverage in ``memory.rule_stats`` and the rules API.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.agents.store import delete_agent
from hagent_app.http import HttpServer
from hagent_app.pipeline.backtest import store as backtest_store
from hagent_app.pipeline.backtest.store import Case
from hagent_app.pipeline.rules.render_pool import shared_pool
from hagent_app.providers.errors import BudgetExceededError
from hagent_app.tools import ToolContext
from helpers.sandbox import SandboxSource, probe_or_skip
from helpers.wait import WAIT_SECONDS, wait_until
from test_backtest import (
    AGREE_WITHIN_ONE,
    DECISION,
    FLOW,
    PY_SANDBOX,
    TEMP,
    YES_NO,
    Env,
    _const,
    _history,
    _json,
    _start,
)

WARM = "{{ states('sensor.lounge_temp') | float > 20 }}"
WRITE_FLOW = [
    {
        "service": "input_number.set_value",
        "entity_id": FLOW,
        "data": {"value": "{{ result }}"},
    }
]


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with _start(tmp_path) as value:
        yield value


@pytest.fixture
async def py_env(tmp_path: Path) -> AsyncIterator[Env]:
    sandbox = await probe_or_skip(tmp_path / "sandbox")
    async with _start(tmp_path, SandboxSource(sandbox)) as value:
        yield value


async def _tool(env: Env, agent: Agent, tool: str, args: dict[str, Any]) -> Any:
    ctx = ToolContext(agent, invocation_id="inv-review")
    return await env.tools.executor().execute(ctx, tool, args)


async def _shadow_rows(env: Env) -> list[dict[str, Any]]:
    def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute("SELECT * FROM rule_shadow_runs ORDER BY created_at")
        return [dict(r) for r in rows]

    return await env.h.db.run(run)


async def _set_state(env: Env, agent: Agent, rule_id: str, state: str) -> Any:
    return await env.call(
        agent, "self.set_rule_state", {"rule_id": rule_id, "state": state}
    )


# ------------------------------------------------- AC1: backtest coverage


async def test_a_backtest_reports_coverage_and_why_cases_did_not_match(
    env: Env,
) -> None:
    agent = await env.agent()
    await _history(env, agent, [("18", 40), ("22", 30), ("25", 30)])
    rule_id = await env.rule(
        agent,
        match="{{ states('sensor.lounge_temp') | float > 20 and"
        " is_state('light.hall', 'on') or inputs['sensor.lounge_temp'] | float"
        " > 21 }}",
        action={"type": "template", "template": "30"},
    )
    result = await _tool(env, agent, "self.backtest_rule", {"rule_id": rule_id})
    assert result.ok, result.error
    data = result.data
    assert data["coverage"] == {
        "considered": 3,
        "matched": 2,
        "answered": 2,
        "declined": 0,
        "rate": pytest.approx(2 / 3),
    }
    [sample] = data["unmatched_samples"]
    seen = sample["seen"]
    assert seen["inputs"] == {TEMP: "18"}
    assert seen["context"] == {}
    assert seen["source"] == "invoke"
    # The recorded state of the input entity, as the template saw it.
    assert seen["states"][TEMP]["state"] == "18"
    times = {"last_changed", "last_updated", "last_reported"}
    assert times <= set(seen["states"][TEMP])
    # An entity outside the scope reads as missing, as states() sees it.
    assert seen["states"]["light.hall"] is None
    assert "note" not in data
    # The stored backtest keeps the figures.
    stored = await env.backtest.backtester.run(agent, rule_id)
    assert (stored["answered"], stored["coverage"]) == (2, pytest.approx(2 / 3))
    [no_match] = [c for c in stored["cases"] if c["outcome"] == "no_match"]
    assert no_match["seen"]["inputs"] == {TEMP: "18"}


async def test_a_backtest_with_no_match_says_so(env: Env) -> None:
    agent = await env.agent()
    await _history(env, agent, [("18", 40), ("19", 40)])
    rule_id = await env.rule(agent, match="{{ data.get('mode') == 'away' }}")
    result = await _tool(env, agent, "self.backtest_rule", {"rule_id": rule_id})
    assert result.ok
    assert result.data["coverage"]["matched"] == 0
    assert result.data["coverage"]["rate"] == 0
    assert "self.test_template" in result.data["note"]
    assert len(result.data["unmatched_samples"]) == 2


async def test_declined_cases_count_as_matched_not_answered(env: Env) -> None:
    agent = await env.agent()
    await _history(env, agent, [("18", 40), ("22", 30)])
    rule_id = await env.rule(agent, action={"type": "template", "template": "decline"})
    result = await env.backtest.backtester.run(agent, rule_id)
    assert (result["matched"], result["answered"], result["declined"]) == (2, 0, 2)


# ----------------------------------------------- AC2: the template test


async def test_test_template_renders_against_the_current_states(env: Env) -> None:
    agent = await env.agent()
    await env.temp("22")
    env.h.ha.commands.clear()
    result = await _tool(
        env, agent, "self.test_template", {"kind": "match", "template": WARM}
    )
    assert result.ok, result.error
    data = result.data
    assert (data["text"], data["value"], data["true"]) == ("True", True, True)
    assert data["variables"]["inputs"] == {TEMP: "22"}
    assert data["states"][TEMP]["state"] == "22"
    # An entity outside the scope reads as unknown.
    result = await _tool(
        env,
        agent,
        "self.test_template",
        {"kind": "action", "template": "{{ states('light.hall') }}"},
    )
    assert result.data["value"] == "unknown"
    assert env.h.ha.commands_of("call_service") == []


async def test_test_template_returns_the_error(env: Env) -> None:
    agent = await env.agent()
    result = await _tool(
        env,
        agent,
        "self.test_template",
        {"template": "{{ area_entities('kitchen') }}"},
    )
    assert result.ok
    assert "area_entities" in result.data["error"]
    assert "value" not in result.data


async def test_test_template_is_bounded(env: Env) -> None:
    agent = await env.agent()
    result = await _tool(
        env,
        agent,
        "self.test_template",
        {"kind": "action", "template": "{% for i in range(5000) %}x{% endfor %}"},
    )
    assert result.ok
    assert len(result.data["text"]) == 4000
    assert result.data["truncated"] is True
    result = await _tool(env, agent, "self.test_template", {"template": "x" * 10_001})
    assert (result.ok, result.error_code) == (False, "invalid_arguments")
    result = await _tool(
        env,
        agent,
        "self.test_template",
        {"template": "{{ x }}", "variables": {"secret": 1}},
    )
    assert (result.ok, result.error_code) == (False, "invalid_arguments")


async def test_test_template_replays_a_past_invocation(env: Env) -> None:
    agent = await env.agent()
    [past] = await _history(env, agent, [("18", 40)])
    rule_id = await env.rule(
        agent,
        match=WARM,
        agreement=AGREE_WITHIN_ONE,
        action={"type": "template", "template": "39"},
    )
    await env.temp("25")
    result = await _tool(
        env,
        agent,
        "self.test_template",
        {"rule_id": rule_id, "kind": "match", "invocation_id": past},
    )
    assert result.ok, result.error
    data = result.data
    assert (data["value"], data["true"]) == (False, False)
    assert data["variables"]["inputs"] == {TEMP: "18"}
    assert data["invocation_id"] == past
    # The agreement template sees the recorded agent result.
    result = await _tool(
        env,
        agent,
        "self.test_template",
        {
            "rule_id": rule_id,
            "kind": "agreement",
            "invocation_id": past,
            "variables": {"rule_result": 39},
        },
    )
    assert result.data["true"] is True
    assert result.data["variables"]["agent_result"] == 40
    # A rule part that is not a template gives an error code.
    result = await _tool(
        env,
        agent,
        "self.test_template",
        {"rule_id": rule_id, "kind": "result"},
    )
    assert (result.ok, result.error_code) == (False, "no_template")


async def test_test_template_refuses_another_agents_invocation(env: Env) -> None:
    agent = await env.agent()
    other = await env.agent(name="Other")
    [past] = await _history(env, other, [("18", 40)])
    env.h.ha.commands.clear()
    result = await _tool(
        env,
        agent,
        "self.test_template",
        {"template": "{{ inputs }}", "invocation_id": past},
    )
    assert (result.ok, result.error_code) == (False, "not_owner")
    assert env.h.ha.commands_of("call_service") == []


# ------------------------------------------------- AC3 and AC4: shadow


async def test_a_shadow_rule_runs_next_to_the_turn_and_never_writes(
    env: Env,
) -> None:
    agent = await env.agent()
    rule_id = await env.rule(
        agent,
        match=WARM,
        action={"type": "template", "template": "40"},
        writes=WRITE_FLOW,
        agreement=AGREE_WITHIN_ONE,
    )
    state = await _set_state(env, agent, rule_id, "shadow")
    assert (state["state"], state["previous_state"]) == ("shadow", "draft")
    await env.temp("22")
    env.turns.answer = _const(41)
    env.h.ha.commands.clear()
    result = await env.invoke(agent)
    # The agent turn answers and takes effect.
    assert (result.path, result.result) == ("agent_turn", 41)
    await wait_until(lambda: not env.backtest.shadows.tasks)
    [row] = await _shadow_rows(env)
    assert row["status"] == "agreed"
    assert row["invocation_id"] == result.invocation_id
    assert row["rule_result"] == "40"
    assert row["agent_result"] == "41"
    assert "input_number.set_value" in row["writes"]
    # The write is recorded, never sent, and has no audit row.
    assert env.h.ha.commands_of("call_service") == []
    audit = await env.h.db.run(
        lambda c: c.execute(
            "SELECT COUNT(*) FROM tool_audit WHERE tool = 'ha.call_service'"
        ).fetchone()[0]
    )
    assert audit == 0
    stats = await env.rule_stats(agent, rule_id)
    [version] = stats["versions"]
    # The live counters stay at 0; the shadow figures count the run.
    assert (version["matched"], version["answered"]) == (0, 0)
    assert version["shadow"]["matches"] == 1
    assert version["shadow"]["agreement_rate"] == 1.0
    assert version["shadow"]["cost_usd"] == 0
    # memory.rule_stats shows the same figures.
    read = await _tool(env, agent, "memory.rule_stats", {"rule_id": rule_id})
    assert read.data["versions"][0]["shadow"]["matches"] == 1


async def test_a_shadow_rule_with_no_match_records_nothing(env: Env) -> None:
    agent = await env.agent()
    rule_id = await env.rule(agent, match=WARM)
    await _set_state(env, agent, rule_id, "shadow")
    await env.temp("18")
    result = await env.invoke(agent)
    assert result.path == "agent_turn"
    await wait_until(lambda: not env.backtest.shadows.tasks)
    assert await _shadow_rows(env) == []


async def test_shadow_rules_never_stop_the_search_for_an_active_rule(
    env: Env,
) -> None:
    agent = await env.agent()
    shadow_id = await env.rule(agent, action={"type": "template", "template": "1"})
    await _set_state(env, agent, shadow_id, "shadow")
    active_id = await env.rule(
        agent, activate=True, action={"type": "template", "template": "2"}
    )
    lists = await env.call(agent, "self.list", {"kind": "rule"})
    assert [r["id"] for r in lists] == [shadow_id, active_id]
    result = await env.invoke(agent)
    # The active rule after the shadow rule answers. No turn, no shadow run.
    assert (result.path, result.result, result.rule_id) == ("rule", 2, active_id)
    assert env.turns.turns == []
    await wait_until(lambda: not env.backtest.shadows.tasks)
    assert await _shadow_rows(env) == []


async def test_every_matching_shadow_rule_runs(env: Env) -> None:
    agent = await env.agent()
    ids = [
        await env.rule(agent, action={"type": "template", "template": str(n)})
        for n in (1, 2)
    ]
    for rule_id in ids:
        await _set_state(env, agent, rule_id, "shadow")
    env.turns.answer = _const(2)
    result = await env.invoke(agent)
    assert (result.path, result.result) == ("agent_turn", 2)
    await wait_until(lambda: len(env.backtest.shadows.tasks) == 0)
    rows = await _shadow_rows(env)
    assert sorted((r["rule_id"], r["status"]) for r in rows) == sorted(
        [(ids[0], "disagreed"), (ids[1], "agreed")]
    )


async def test_a_promoted_shadow_rule_answers(env: Env) -> None:
    agent = await env.agent()
    rule_id = await env.rule(agent, action={"type": "template", "template": "7"})
    await _set_state(env, agent, rule_id, "shadow")
    assert (await env.invoke(agent)).path == "agent_turn"
    await wait_until(lambda: not env.backtest.shadows.tasks)
    await _set_state(env, agent, rule_id, "active")
    result = await env.invoke(agent)
    assert (result.path, result.result) == ("rule", 7)


async def test_a_python_shadow_run_never_writes(py_env: Env) -> None:
    env = py_env
    agent = await env.agent(**PY_SANDBOX)
    rule_id = await env.rule(
        agent,
        action={"type": "python", "script": "print(40)"},
        writes=WRITE_FLOW,
    )
    await _set_state(env, agent, rule_id, "shadow")
    env.turns.answer = _const(40)
    env.h.ha.commands.clear()
    result = await env.invoke(agent)
    assert (result.path, result.result) == ("agent_turn", 40)
    await wait_until(lambda: not env.backtest.shadows.tasks)
    [row] = await _shadow_rows(env)
    assert row["status"] == "agreed", row["detail"]
    assert "input_number.set_value" in row["writes"]
    assert env.h.ha.commands_of("call_service") == []


async def test_a_decision_shadow_run_counts_its_cost(env: Env) -> None:
    agent = await env.agent(decision_model=DECISION)
    rule_id = await env.rule(
        agent,
        action=YES_NO,
        result="{{ 'cold' if answers.cold.probability > 0.5 else 'warm' }}",
    )
    await _set_state(env, agent, rule_id, "shadow")
    env.turns.answer = _const("cold")
    result = await env.invoke(agent)
    assert result.path == "agent_turn"
    await wait_until(lambda: not env.backtest.shadows.tasks)
    [row] = await _shadow_rows(env)
    assert row["status"] == "agreed"
    # The decision request carries the shadow run ID, not the invocation.
    [invocation] = env.decisions.invocations
    assert invocation == row["id"]
    assert invocation != result.invocation_id
    assert row["cost_pusd"] == env.decisions.cost_pusd
    stats = await env.rule_stats(agent, rule_id)
    assert stats["versions"][0]["shadow"]["cost_usd"] > 0
    live = await env.router.get(result.invocation_id)
    assert live is not None
    assert live["path"] == "agent_turn"


async def test_a_spent_budget_stops_decision_shadow_runs(env: Env) -> None:
    agent = await env.agent(decision_model=DECISION)
    rule_id = await env.rule(agent, action=YES_NO)
    await _set_state(env, agent, rule_id, "shadow")
    env.providers.fake_meter.remaining = 0  # type: ignore[assignment]
    await env.invoke(agent)
    await wait_until(lambda: not env.backtest.shadows.tasks)
    [row] = await _shadow_rows(env)
    assert row["status"] == "budget"
    assert env.decisions.requests == []
    # A spent budget during the run is recorded too.
    env.providers.fake_meter.remaining = 1  # type: ignore[assignment]
    env.decisions.error = BudgetExceededError("daily budget is spent", "agent")
    await env.invoke(agent)
    await wait_until(lambda: not env.backtest.shadows.tasks)
    rows = await _shadow_rows(env)
    assert [r["status"] for r in rows] == ["budget", "budget"]


async def test_a_template_shadow_run_ignores_a_spent_budget(env: Env) -> None:
    agent = await env.agent()
    rule_id = await env.rule(agent)
    await _set_state(env, agent, rule_id, "shadow")
    env.providers.fake_meter.remaining = 0  # type: ignore[assignment]
    env.turns.answer = _const("on")
    await env.invoke(agent)
    await wait_until(lambda: not env.backtest.shadows.tasks)
    [row] = await _shadow_rows(env)
    assert row["status"] == "agreed"


async def test_a_dry_run_starts_no_shadow_run(env: Env) -> None:
    agent = await env.agent()
    rule_id = await env.rule(agent)
    await _set_state(env, agent, rule_id, "shadow")
    env.backtest.turn_finished("unknown", ok=True, result=1, turn_id=None)
    capture_id = "c" * 32
    from hagent_app.pipeline.stage import RuleRequest  # noqa: PLC0415
    from hagent_app.router import InvocationRequest  # noqa: PLC0415

    request = RuleRequest(capture_id, agent, InvocationRequest(agent.id, "invoke"))
    await env.backtest.try_rules(request)
    env.backtest.turn_finished(capture_id, ok=False, result=1, turn_id=None)
    assert env.backtest.shadows.tasks == []
    assert await _shadow_rows(env) == []


async def test_stop_cancels_running_shadow_runs(env: Env) -> None:
    agent = await env.agent(decision_model=DECISION)
    rule_id = await env.rule(agent, action=YES_NO)
    await _set_state(env, agent, rule_id, "shadow")
    gate = asyncio.Event()
    started = asyncio.Event()
    original = env.decisions.decide

    async def slow(request: Any, *, agent_id: str | None) -> Any:
        started.set()
        await gate.wait()
        return await original(request, agent_id=agent_id)

    env.decisions.decide = slow  # type: ignore[method-assign]
    await env.invoke(agent)
    await asyncio.wait_for(started.wait(), WAIT_SECONDS)
    await env.backtest.shadows.stop()
    [row] = await _shadow_rows(env)
    assert row["status"] == "cancelled"


async def test_a_cancel_before_the_match_records_nothing(env: Env) -> None:
    """Review M2: a run that has not matched yet leaves no row."""
    agent = await env.agent()
    rule_id = await env.rule(agent)
    await _set_state(env, agent, rule_id, "shadow")
    shadows = env.backtest.shadows
    reached = asyncio.Event()

    async def held(_agent_id: str, _rule: Any) -> bool:
        # Hold the run before its match, until the cancel arrives.
        reached.set()
        await asyncio.Event().wait()
        return True

    shadows._still_shadow = held  # type: ignore[method-assign,assignment]
    await env.invoke(agent)
    await asyncio.wait_for(reached.wait(), WAIT_SECONDS)
    await shadows.stop()
    assert await _shadow_rows(env) == []


async def test_a_spent_budget_records_nothing_without_a_match(env: Env) -> None:
    """Review M2: the budget check runs only after the (free) match."""
    agent = await env.agent(decision_model=DECISION)
    rule_id = await env.rule(agent, action=YES_NO, match="{{ false }}")
    await _set_state(env, agent, rule_id, "shadow")
    env.providers.fake_meter.remaining = 0  # type: ignore[assignment]
    await env.invoke(agent)
    await wait_until(lambda: not env.backtest.shadows.tasks)
    assert await _shadow_rows(env) == []


async def test_a_rule_changed_during_the_turn_gets_no_shadow_run(env: Env) -> None:
    """Review L2: the capture is stale when the rule left shadow or changed."""
    agent = await env.agent()
    rule_id = await env.rule(agent)
    await _set_state(env, agent, rule_id, "shadow")

    def answer(_turn: Any) -> Any:
        return "on"

    env.turns.answer = answer
    gate = asyncio.Event()
    env.turns.gate = gate
    task = asyncio.create_task(env.invoke(agent))
    await wait_until(lambda: len(env.turns.turns) == 1)
    # The agent turns the rule off during its own turn.
    await _set_state(env, agent, rule_id, "off")
    gate.set()
    await task
    await wait_until(lambda: not env.backtest.shadows.tasks)
    assert await _shadow_rows(env) == []
    # A new version during the turn: the captured version is stale too.
    await _set_state(env, agent, rule_id, "shadow")
    gate.clear()
    task = asyncio.create_task(env.invoke(agent))
    await wait_until(lambda: len(env.turns.turns) == 2)
    await env.call(
        agent,
        "self.update",
        {
            "kind": "rule",
            "item_id": rule_id,
            "spec": {
                "name": "v2",
                "match": "{{ true }}",
                "action": {"type": "template", "template": "on"},
            },
        },
    )
    await _set_state(env, agent, rule_id, "shadow")
    gate.set()
    await task
    await wait_until(lambda: not env.backtest.shadows.tasks)
    assert await _shadow_rows(env) == []


async def test_shadow_renders_use_their_own_pool_owner(env: Env) -> None:
    """Review L3: simulation renders never take the live render slots."""
    owners: list[str] = []
    pool = shared_pool()
    original = pool.render

    async def spy(*args: Any, owner: str = "", **kwargs: Any) -> Any:
        owners.append(owner)
        return await original(*args, owner=owner, **kwargs)

    agent = await env.agent()
    rule_id = await env.rule(agent)
    await _set_state(env, agent, rule_id, "shadow")
    env.turns.answer = _const("on")
    pool.render = spy  # type: ignore[method-assign]
    try:
        await env.invoke(agent)
        await wait_until(lambda: not env.backtest.shadows.tasks)
        await _tool(env, agent, "self.test_template", {"template": "{{ 1 }}"})
    finally:
        del pool.render
    assert owners
    assert set(owners) == {f"{agent.id}:sim"}


async def test_an_eleventh_shadow_rule_is_refused(env: Env) -> None:
    """Review L4: no silent cap on the shadow rules of an agent."""
    agent = await env.agent()
    ids = [await env.rule(agent) for _ in range(11)]
    for rule_id in ids[:10]:
        await _set_state(env, agent, rule_id, "shadow")
    result = await _tool(
        env, agent, "self.set_rule_state", {"rule_id": ids[10], "state": "shadow"}
    )
    assert (result.ok, result.error_code) == (False, "too_many_shadow_rules")
    # A rule that is in shadow already can be set to shadow again.
    again = await _tool(
        env, agent, "self.set_rule_state", {"rule_id": ids[0], "state": "shadow"}
    )
    assert again.ok


async def test_the_self_tool_publishes_a_rule_change(env: Env) -> None:
    """Review L5: the self path sends the same event as the rules API."""
    events: list[tuple[str, str, Any]] = []
    env.backtest.publish = lambda action, rule_id, data: events.append(  # type: ignore[method-assign]
        (action, rule_id, data)
    )
    agent = await env.agent()
    rule_id = await env.rule(agent)
    await _set_state(env, agent, rule_id, "shadow")
    assert events == [("updated", rule_id, {"agent_id": agent.id, "version": 1})]


async def test_shadow_runs_are_purged_capped_and_go_with_the_agent(
    env: Env,
) -> None:
    """Review M1: rule_shadow_runs does not grow without limit."""
    agent = await env.agent()
    rule_id = await env.rule(
        agent, action={"type": "template", "template": "{{ 'x' * 3 }}"}
    )
    await _set_state(env, agent, rule_id, "shadow")
    env.turns.answer = _const("y" * 10_000)
    await env.invoke(agent)
    await wait_until(lambda: not env.backtest.shadows.tasks)
    [row] = await _shadow_rows(env)
    assert len(row["agent_result"]) < 4100
    assert '"truncated"' in row["agent_result"]
    # The retention purge deletes old shadow runs.
    old = (datetime.now(UTC) - timedelta(days=40)).isoformat()
    await env.h.db.run(
        lambda c: c.execute("UPDATE rule_shadow_runs SET created_at = ?", (old,))
    )
    _records, _cases, shadows = await env.backtest.purge()
    assert shadows == 1
    assert await _shadow_rows(env) == []
    # The newest rows of a version stay, older rows go.
    await env.h.db.run(lambda c: _fill_shadow_rows(c, agent.id, rule_id, 600))
    assert len(await _shadow_rows(env)) == 500
    # Deleting the agent deletes its shadow runs.
    await env.h.db.run(lambda c: delete_agent(c, agent.id, "keep"))
    assert await _shadow_rows(env) == []


def _fill_shadow_rows(
    conn: sqlite3.Connection, agent_id: str, rule_id: str, count: int
) -> None:
    for n in range(count):
        backtest_store.insert_shadow_run(
            conn,
            f"{n:032x}",
            agent_id=agent_id,
            rule_id=rule_id,
            version=1,
            invocation_id="i",
            turn_id=None,
            case=Case("i", f"2026-11-22T00:{n // 60:02d}:{n % 60:02d}", "agreed"),
            cost_pusd=0,
        )


async def test_test_template_filters_recorded_inputs_by_the_scope(env: Env) -> None:
    """Review N4: recorded inputs outside today's scope do not show."""
    agent = await env.agent()
    [past] = await _history(env, agent, [("18", 40)])
    await env.h.db.run(
        lambda c: c.execute(
            "UPDATE invocation_records SET inputs = ? WHERE invocation_id = ?",
            (json.dumps({TEMP: "18", "light.hall": "on"}), past),
        )
    )
    result = await _tool(
        env,
        agent,
        "self.test_template",
        {"template": "{{ inputs | count }}", "invocation_id": past},
    )
    assert result.ok, result.error
    assert result.data["variables"]["inputs"] == {TEMP: "18"}
    assert result.data["value"] == 1


# ----------------------------------------------------- AC5: coverage


async def test_rule_stats_without_a_rule_reports_coverage(env: Env) -> None:
    agent = await env.agent()
    await _history(env, agent, [("18", 40)])
    rule_id = await env.rule(agent, activate=True, match=WARM)
    await env.temp("22")
    assert (await env.invoke(agent)).path == "rule"
    assert (await env.invoke(agent)).path == "rule"
    result = await _tool(env, agent, "memory.rule_stats", {"days": 7})
    assert result.ok, result.error
    data = result.data
    assert (data["invocations"], data["answered_by_rules"]) == (3, 2)
    assert data["share"] == pytest.approx(2 / 3)
    assert data["by_source"] == [
        {
            "source": "invoke",
            "invocations": 3,
            "answered_by_rules": 2,
            "share": pytest.approx(2 / 3),
        }
    ]
    assert data["rules"] == [
        {
            "rule_id": rule_id,
            "answered": 2,
            "not_answered": 0,
            "share": pytest.approx(2 / 3),
        }
    ]
    # Another agent's invocations do not count.
    other = await env.agent(name="Other")
    result = await _tool(env, other, "memory.rule_stats", {})
    assert result.data["invocations"] == 0
    assert result.data["share"] is None


# ------------------------------------------------------------- the API


@pytest.fixture
async def api(env: Env) -> AsyncIterator[TestClient[Any, Any]]:
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(env.backtest.routes())
    async with TestClient(TestServer(http.make_app())) as client:
        yield client


async def test_the_api_sets_shadow_and_lists_shadow_runs_and_coverage(
    env: Env,
    api: TestClient[Any, Any],
) -> None:
    agent = await env.agent()
    rule_id = await env.rule(agent)
    base = f"/api/agents/{agent.id}/rules"
    # The user can set a draft to shadow, but not activate a draft.
    status, body = await _json(
        await api.post(f"{base}/{rule_id}/state", json={"state": "shadow"})
    )
    assert (status, body["state"]) == (200, "shadow")
    status, body = await _json(
        await api.post(f"{base}/{rule_id}/state", json={"state": "bogus"})
    )
    assert (status, body["error"]["code"]) == (400, "invalid_body")
    env.turns.answer = _const("on")
    await env.invoke(agent)
    await wait_until(lambda: not env.backtest.shadows.tasks)
    status, body = await _json(await api.get(f"{base}/{rule_id}/shadow-runs"))
    assert status == 200
    [run] = body["shadow_runs"]
    assert (run["status"], run["rule_result"], run["agent_result"]) == (
        "agreed",
        "on",
        "on",
    )
    status, body = await _json(await api.get(f"{base}/{rule_id}"))
    assert body["state"] == "shadow"
    assert body["versions"][0]["shadow"]["matches"] == 1
    status, body = await _json(await api.get(f"{base}/coverage?days=3"))
    assert status == 200
    assert (body["days"], body["invocations"], body["answered_by_rules"]) == (3, 1, 0)
    # The backtest route reports the coverage too.
    status, body = await _json(await api.post(f"{base}/{rule_id}/backtests", json={}))
    assert status == 200
    assert (body["candidates"], body["matched"], body["answered"]) == (1, 1, 1)
    assert body["coverage"] == 1.0
    # An eleventh shadow rule gives 409 (review L4).
    for _ in range(9):
        await _set_state(env, agent, await env.rule(agent), "shadow")
    last = await env.rule(agent)
    status, body = await _json(
        await api.post(f"{base}/{last}/state", json={"state": "shadow"})
    )
    assert (status, body["error"]["code"]) == (409, "too_many_shadow_rules")
    status, _body = await _json(await api.get(f"{base}/coverage?days=99"))
    assert status == 400
    # Another agent sees none of the shadow runs.
    other = await env.agent(name="Other")
    status, body = await _json(
        await api.get(f"/api/agents/{other.id}/rules/{rule_id}/shadow-runs")
    )
    assert body["shadow_runs"] == []
