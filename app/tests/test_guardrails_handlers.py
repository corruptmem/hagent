"""The guardrails of task-51.4 on the handler types and tools of task-51.3.

The tests use the app of ``test_handlers.py`` (fake chat models behind the
real meter). They prove:

- a model-call handler is under the guard of the handler stage:
  ``max_model_calls`` refuses its call before the model gets it;
- ``self.ask_model`` and ``self.decide`` use the guard of the invocation:
  their calls count toward ``max_model_calls`` with the handler calls;
- ``self.change_pipeline`` counts each change toward
  ``max_pipeline_changes_per_day`` and refuses a whole batch past it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from hagent_app.guardrails.runtime import (
    InvocationGuard,
    current_guard,
    start_invocation,
)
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


async def _strong_calls(env: Env) -> int:
    rows = await env.rows(
        "SELECT COUNT(*) AS n FROM provider_calls WHERE model = 'gpt-strong'"
    )
    return int(rows[0]["n"])


# ------------------------------------------------- model-call handlers


async def test_a_model_handler_counts_toward_max_model_calls(henv: Env) -> None:
    env = henv
    agent = await env.agent(guardrails__max_model_calls=0)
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
    agent = await env.agent(tools__self=True, guardrails__max_model_calls=1)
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
    agent = await env.agent(tools__self=True)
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
