"""The LLM and decision calls of code (TASK-66.5, design-code-first 10.2).

The tests use the app of ``test_handlers.py``: fake chat models behind the
real meter, and the real guard. Each call goes through ``CodeCalls``, as a
call frame of a worker does, in a task that starts the guard of its
invocation as the router does. They prove that ``llm.ask`` and
``llm.decide`` refuse an unknown model and a model out of
``allowed_models`` before the provider (TASK-157), and meet the call limit
of one invocation and the daily budget, and that each spent call counts
toward the budget of the agent with its invocation.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.models import Agent
from hagent_app.code.calls import CodeCalls
from hagent_app.guardrails.runtime import clear_context, start_invocation
from hagent_app.providers.meter import current_invocation
from hagent_app.tools.audit import AuditEntry
from hagent_app.tools.base import ToolResult
from helpers.fake_ha import FakeHA
from helpers.model_env import DECIDER, STRONG, Env, app_env

ASK = {"model": STRONG, "question": "Is it cold?"}
DECIDE = {
    "model": DECIDER,
    "values": {"t": 18},
    "questions": [{"type": "yes_no", "name": "cold", "text": "Cold?"}],
}
UNKNOWN = {"provider": "openai", "model": "gpt-no-such-model"}


@pytest.fixture
async def env(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Env]:
    async with app_env(fake_ha, tmp_path) as value:
        # A plain text answer: one model request for each question.
        value.scripts[STRONG["model"]].final = None
        yield value


async def _agent(env: Env, **changes: Any) -> Agent:
    changes.setdefault("tools__self", False)
    return await env.agent(kind="code", **changes)


async def _invocation(
    env: Env,
    agent: Agent,
    invocation_id: str,
    body: Callable[[CodeCalls], Awaitable[list[ToolResult]]],
) -> list[ToolResult]:
    """Run ``body`` as one invocation: its own task, its own guard, and the
    invocation ID of the meter, as ``RouterComponent._run`` sets them."""
    current = await env.agents.get(agent.id)
    assert current is not None

    async def run() -> list[ToolResult]:
        clear_context()
        current_invocation.set(invocation_id)
        start_invocation(current.id, current.definition)
        executor = env.tools.executor().for_code()
        return await body(CodeCalls(executor, current, invocation_id, "event"))

    return await asyncio.create_task(run())


def _asks(count: int, args: dict[str, Any] = ASK) -> Any:
    async def body(calls: CodeCalls) -> list[ToolResult]:
        return [await calls.run("llm.ask", args) for _ in range(count)]

    return body


async def _audit(env: Env, agent: Agent) -> list[AuditEntry]:
    audit = env.tools.audit
    assert audit is not None
    return await audit.entries(agent.id)


async def _calls_of(env: Env, model: str) -> list[dict[str, Any]]:
    return await env.rows("SELECT * FROM provider_calls WHERE model = ?", model)


async def test_llm_ask_spends_the_budget_of_the_agent_with_the_invocation(
    env: Env,
) -> None:
    agent = await _agent(env)
    [result] = await _invocation(env, agent, "inv-1", _asks(1))
    assert result.ok, (result.error_code, result.error)
    [row] = await _calls_of(env, STRONG["model"])
    assert (row["agent_id"], row["invocation_id"]) == (agent.id, "inv-1")
    assert row["cost_pusd"] > 0
    [entry] = [e for e in await _audit(env, agent) if e.tool == "llm.ask"]
    assert (entry.origin, entry.invocation_id, entry.status) == ("code", "inv-1", "ok")


@pytest.mark.parametrize(
    ("model", "patterns", "code"),
    [
        (UNKNOWN, ("*",), "model_unknown"),
        (STRONG, ("openrouter/*", "openai/gpt-5-mini"), "model_not_allowed"),
    ],
)
async def test_llm_ask_never_sends_a_refused_model(
    env: Env, model: dict[str, str], patterns: tuple[str, ...], code: str
) -> None:
    agent = await _agent(env)
    env.allowed[:] = patterns
    [result] = await _invocation(env, agent, "inv-1", _asks(1, {**ASK, "model": model}))
    assert result.error_code == code, result.error
    assert (
        env.scripts.get(model["model"]) is None or not env.scripts[model["model"]].runs
    )
    assert await _calls_of(env, model["model"]) == []


async def test_each_invocation_has_its_own_model_call_count(env: Env) -> None:
    """max_model_calls of the core counts the calls of one invocation, with
    the guard that the router starts for it. Two invocations each make
    their two calls; the third call of each fails."""
    agent = await _agent(env, guardrails__max_model_calls=2)
    for invocation_id in ("inv-a", "inv-b"):
        results = await _invocation(env, agent, invocation_id, _asks(3))
        assert [r.ok for r in results] == [True, True, False], invocation_id
        assert results[2].error_code == "guardrail"
        assert results[2].error is not None
        assert results[2].error.startswith("model_call_limit")
    assert len(await _calls_of(env, STRONG["model"])) == 4


async def test_the_worker_model_call_limit_counts_both_llm_tools(env: Env) -> None:
    agent = await _agent(env, worker__model_calls=2)

    async def body(calls: CodeCalls) -> list[ToolResult]:
        return [
            await calls.run("llm.ask", ASK),
            await calls.run("llm.decide", DECIDE),
            await calls.run("llm.ask", ASK),
        ]

    results = await _invocation(env, agent, "inv-1", body)
    assert [r.error_code for r in results] == [None, None, "model_call_limit"]
    assert len(env.decisions.requests) == 1
    assert len(await _calls_of(env, STRONG["model"])) == 1


async def test_llm_calls_stop_at_the_daily_budget(env: Env) -> None:
    """The meter of the test app reads the per-agent budgets of its own
    options; the app meter reads budget.daily_usd of the core the same way.
    A spent budget refuses the call before the model runs."""
    agent = await _agent(env)
    assert env.meter is not None
    env.meter.set_agent_budgets({agent.id: 0.0})
    [result] = await _invocation(env, agent, "inv-1", _asks(1))
    assert result.error_code == "budget", (result.error_code, result.error)
    assert env.scripts[STRONG["model"]].runs == 0
    entries = await _audit(env, agent)
    assert [(e.tool, e.status, e.origin) for e in entries] == [
        ("llm.ask", "error", "code")
    ]


@pytest.mark.parametrize(
    ("model", "patterns", "code"),
    [
        (UNKNOWN, ("*",), "model_unknown"),
        (DECIDER, ("openrouter/*",), "model_not_allowed"),
    ],
)
async def test_llm_decide_never_sends_a_refused_model(
    env: Env, model: dict[str, str], patterns: tuple[str, ...], code: str
) -> None:
    agent = await _agent(env)
    env.allowed[:] = patterns

    async def body(calls: CodeCalls) -> list[ToolResult]:
        return [await calls.run("llm.decide", {**DECIDE, "model": model})]

    [result] = await _invocation(env, agent, "inv-1", body)
    assert result.error_code == code, result.error
    assert env.decisions.requests == []


async def test_llm_list_models_reads_the_app_catalogue(env: Env) -> None:
    """TASK-157: ``hagent.llm.list_models`` from code, with no model call."""
    agent = await _agent(env)

    async def body(calls: CodeCalls) -> list[ToolResult]:
        return [await calls.run("llm.list_models", {"text": "gpt", "limit": 2})]

    [result] = await _invocation(env, agent, "inv-1", body)
    assert result.ok, (result.error_code, result.error)
    assert 0 < len(result.data["models"]) <= 2
    assert all("allowed" in m for m in result.data["models"])
    # TASK-222, TASK-223: the measured use and the operator label.
    assert all({"usage", "tier", "note"} <= set(m) for m in result.data["models"])
    assert await env.rows("SELECT id FROM provider_calls") == []
