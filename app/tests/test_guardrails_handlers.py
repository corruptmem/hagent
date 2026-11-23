"""The guardrails of task-51.4 on the handler types and tools of task-51.3.

The tests use the app of ``test_handlers.py`` (fake chat models behind the
real meter). They prove:

- a model-call handler is under the guard of the handler stage: a price
  limit or ``max_model_calls`` refuses its call before the model gets it;
- ``self.ask_model`` and ``self.decide`` use the guard of the invocation:
  their calls count toward ``max_model_calls`` with the handler calls, and
  meet the price limits;
- ``self.change_pipeline`` counts each change toward
  ``max_pipeline_changes_per_day`` and refuses a whole batch past it;
- a manual rollback refuses, and the automatic rollback turns off, a
  running handler whose own model the current core no longer allows.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.guardrails import rollback
from hagent_app.guardrails.runtime import (
    InvocationGuard,
    current_guard,
    start_invocation,
)
from hagent_app.pipeline import store as pipeline_store
from hagent_app.pipeline.service import PipelineService
from hagent_app.pipeline.store import PipelineError
from hagent_app.providers.decisions import DecisionRequest, DecisionResult
from helpers.fake_ha import FakeHA
from test_handlers import (
    DECIDER,
    FALLBACK_ANSWER,
    STRONG,
    Env,
    _model_spec,
    app_env,
)


@pytest.fixture
async def henv(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Env]:
    """The app of test_handlers.py."""
    async with app_env(fake_ha, tmp_path) as value:
        yield value


# gpt-strong costs USD 5 per million input tokens (PRICES of test_handlers).
CHEAP_STRONG = {**STRONG, "max_input_usd_per_mtok": 1}


async def _strong_calls(env: Env) -> int:
    rows = await env.rows(
        "SELECT COUNT(*) AS n FROM provider_calls WHERE model = 'gpt-strong'"
    )
    return int(rows[0]["n"])


# ------------------------------------------------- model-call handlers


async def test_a_model_handler_past_its_price_limit_never_calls_the_model(
    henv: Env,
) -> None:
    env = henv
    agent = await env.agent(guardrails__models=[CHEAP_STRONG])
    await env.add_handler(agent, _model_spec())
    result = await env.invoke(agent)
    assert (result.path, result.result) == ("agent_turn", FALLBACK_ANSWER)
    [step] = list(result.handler_chain)
    assert step["outcome"] == "failed"
    assert step["reason"].startswith("guardrail: price_limit")
    assert env.scripts[STRONG["model"]].runs == 0
    assert await _strong_calls(env) == 0


async def test_a_model_handler_counts_toward_max_model_calls(henv: Env) -> None:
    env = henv
    agent = await env.agent(guardrails__models=[STRONG], guardrails__max_model_calls=0)
    await env.add_handler(agent, _model_spec())
    result = await env.invoke(agent)
    [step] = list(result.handler_chain)
    assert step["outcome"] == "failed"
    assert step["reason"].startswith("guardrail: model_call_limit")
    assert env.scripts[STRONG["model"]].runs == 0
    assert await _strong_calls(env) == 0
    # The fallback turn's own calls are not counted: it answers.
    assert result.result == FALLBACK_ANSWER


# ------------------------------------------- self.ask_model, self.decide


async def test_ask_model_shares_the_counter_of_the_invocation(henv: Env) -> None:
    env = henv
    agent = await env.agent(
        tools__self=True, guardrails__models=[STRONG], guardrails__max_model_calls=1
    )
    # A plain text answer: one model request for each question.
    env.scripts[STRONG["model"]].final = None
    current = await env.agents.get(agent.id)
    # The router starts one guard for each invocation; here the test task
    # is the invocation.
    guard = start_invocation(agent.id, current.definition)
    ask = {"model": STRONG, "question": "Is it cold?"}
    first = await env.call(agent, "self.ask_model", ask)
    assert first.ok, (first.error_code, first.error)
    second = await env.call(agent, "self.ask_model", ask)
    assert second.error_code == "guardrail"
    assert second.error is not None
    assert second.error.startswith("model_call_limit")
    assert guard.model_calls == 1
    assert await _strong_calls(env) == 1


async def test_ask_model_meets_the_price_limit(henv: Env) -> None:
    env = henv
    agent = await env.agent(tools__self=True, guardrails__models=[CHEAP_STRONG])
    refused = await env.call(
        agent, "self.ask_model", {"model": STRONG, "question": "Is it cold?"}
    )
    assert refused.error_code == "guardrail"
    assert refused.error is not None
    assert refused.error.startswith("price_limit")
    assert env.scripts[STRONG["model"]].runs == 0
    assert await _strong_calls(env) == 0


async def test_decide_runs_under_the_guard_of_the_invocation(henv: Env) -> None:
    env = henv
    seen: list[InvocationGuard | None] = []
    inner = env.decisions.decide

    async def decide(
        request: DecisionRequest, *, agent_id: str | None
    ) -> DecisionResult:
        seen.append(current_guard.get())
        return await inner(request, agent_id=agent_id)

    env.decisions.decide = decide  # type: ignore[method-assign]
    agent = await env.agent(tools__self=True, guardrails__models=[DECIDER])
    current = await env.agents.get(agent.id)
    guard = start_invocation(agent.id, current.definition)
    result = await env.call(
        agent,
        "self.decide",
        {
            "model": DECIDER,
            "values": {"t": 18},
            "questions": [{"type": "yes_no", "name": "cold", "text": "Cold?"}],
        },
    )
    assert result.ok, (result.error_code, result.error)
    assert seen == [guard]


# ------------------------------------------------ self.change_pipeline


async def test_change_pipeline_counts_each_change_and_refuses_a_whole_batch(
    henv: Env,
) -> None:
    env = henv
    agent = await env.agent(guardrails__max_pipeline_changes_per_day=3)
    spec = {
        "name": "a",
        "match": "{{ true }}",
        "action": {"type": "template", "template": "a"},
    }

    def adds(count: int) -> dict[str, Any]:
        return {
            "changes": [
                {"op": "add", "spec": {**spec, "name": f"r{i}"}} for i in range(count)
            ],
            "reason": "batch",
        }

    refused = await env.call(agent, "self.change_pipeline", adds(4))
    assert refused.error_code == "change_limit"
    assert await env.rows("SELECT id FROM rules WHERE agent_id = ?", agent.id) == []
    done = await env.call(agent, "self.change_pipeline", adds(3))
    assert done.ok, (done.error_code, done.error)
    one_more = await env.call(agent, "self.change_pipeline", adds(1))
    assert one_more.error_code == "change_limit"
    rows = await env.rows("SELECT id FROM rules WHERE agent_id = ?", agent.id)
    assert len(rows) == 3
    [version] = await env.rows(
        "SELECT changes FROM pipeline_versions WHERE agent_id = ? AND author = 'agent'",
        agent.id,
    )
    assert version["changes"] == 3


# -------------------------------------------- rollbacks and handler models


async def _forbidden_handler(env: Env) -> tuple[Any, str]:
    """An agent whose version 2 has an active model handler on STRONG, and
    whose version 3 removed it; then the user removes STRONG from the
    allowlist."""
    agent = await env.agent(guardrails__models=[STRONG])
    handler = await env.add_handler(agent, _model_spec())
    await env.ok(
        agent,
        "self.change_pipeline",
        {"changes": [{"op": "remove", "handler_id": handler}], "reason": "gone"},
    )
    current = await env.agents.get(agent.id)
    data = current.definition.to_data()
    data["guardrails"]["models"] = []
    await env.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    return agent, handler


async def test_a_manual_rollback_refuses_a_handler_model_the_core_forbids(
    henv: Env,
) -> None:
    env = henv
    agent, _ = await _forbidden_handler(env)
    service = PipelineService()
    service.bind(env.db)
    number, _ = await env.db.run(lambda c: pipeline_store.current(c, agent.id))
    with pytest.raises(PipelineError) as err:
        await service.rollback(agent.id, number - 1, reason="back", author="user")
    assert err.value.code == "not_allowed"
    assert "gpt-strong" in err.value.message


async def test_the_automatic_rollback_turns_off_a_forbidden_model_handler(
    henv: Env,
) -> None:
    env = henv
    agent, handler = await _forbidden_handler(env)
    number, _ = await env.db.run(lambda c: pipeline_store.current(c, agent.id))
    good = number - 1  # the version with the active model handler
    now = datetime.now(UTC)

    def arrange(conn: Any) -> None:
        conn.execute(
            "UPDATE pipeline_versions SET created_at = ?, author = 'user'"
            " WHERE agent_id = ? AND version <= ?",
            ((now - timedelta(days=10)).isoformat(), agent.id, good),
        )
        conn.execute(
            "UPDATE pipeline_versions SET created_at = ? WHERE agent_id = ?"
            " AND version = ?",
            ((now - timedelta(hours=12)).isoformat(), agent.id, number),
        )
        for i in range(70):
            bad = i >= 40
            version = number if bad else good
            when = now - (timedelta(hours=6) if bad else timedelta(days=5))
            chain = (
                json.dumps([{"handler_id": "x", "outcome": "failed", "reason": "x"}])
                if bad
                else "[]"
            )
            conn.execute(
                "INSERT INTO invocations (id, agent_id, queue_key, source,"
                " source_key, dry_run, request, created_at, status, path,"
                " cost_pusd, pipeline_version, handler_chain)"
                " VALUES (?, ?, ?, 'invoke', 'invoke', 0, '{}', ?, 'ok',"
                " 'rule', 0, ?, ?)",
                (
                    f"g-{i}",
                    agent.id,
                    agent.id,
                    (when + timedelta(seconds=i)).isoformat(),
                    version,
                    chain,
                ),
            )

    await env.db.run(arrange)
    record = await env.db.run(lambda c: rollback.evaluate(c, agent.id, now))
    assert record is not None
    assert record["outcome"] == "rolled_back"
    assert "gpt-strong" in record["reason"]
    assert "turned off" in record["reason"]
    _, config = await env.db.run(lambda c: pipeline_store.current(c, agent.id))
    [restored] = [h for h in config.handlers if h.id == handler]
    assert restored.state == "off"
