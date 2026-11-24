"""Forked turns (task-58, ADR 2026-11-24 "Run forked turns off the main thread").

The tests start the app of ``test_handlers.py``: ``default_components``
with FakeHA, and fake chat models behind the real meter. No test calls a
provider or a live HA instance. They prove:

- ``self.fork`` returns the fork ID at once; the fork starts from the main
  history (same instructions and entries, so the provider cache covers
  them) and runs in its own turn;
- the fork turn never goes into the main history; the main history gets
  one short marker; ``memory.search``, ``memory.read_turn`` and the chat
  timeline find the fork;
- a fork runs outside the queue: it never blocks a main invocation, and
  mode ``restart`` never cancels it; the router limits the forks of an
  agent;
- a fork uses the core of the agent: its scope, its budget and its model;
  it cannot start a fork;
- a model-call handler with ``fork: true`` answers at once and runs its
  model call in a fork;
- a fork never resumes in a lane after a restart, and never moves the
  minimum wake-up.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.chat import queries as chat_queries
from hagent_app.config import ConfigError
from hagent_app.guardrails import rollback
from hagent_app.router import coalesce
from hagent_app.router import store as router_store
from hagent_app.router.config import RouterConfig
from hagent_app.router.forks import ForkError, fork_request
from hagent_app.router.models import InvocationRequest, InvocationResult
from hagent_app.rules.spec import RuleSpec
from hagent_app.scheduler import store as scheduler_store
from hagent_app.tools import ToolContext
from hagent_app.turns.prompt import FORK_TASK_NOTE
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.wait import wait_until
from pydantic import ValidationError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo
from pydantic_ai.usage import RequestUsage
from test_handlers import FALLBACK, STRONG, Env, app_env

FORK_ASK = "please fork"
FORK_TASK = "review the rules of the hall"
FORK_RESULT = "the fork found nothing to change"
MAIN_REPLY = "main done"


class Brain:
    """The fake fallback model: it plays the main thread and the forks.

    - A prompt with ``Source: fork`` is a fork. It waits for ``gate`` (if
      set), calls ``fork_tool`` once (if set), then answers ``FORK_RESULT``.
    - A prompt with ``FORK_ASK`` calls ``self.fork`` once, then answers.
    - Any other prompt answers ``MAIN_REPLY`` at once.
    """

    def __init__(self) -> None:
        self.gate: asyncio.Event | None = None
        self.fork_tool: tuple[str, dict[str, Any]] | None = None
        self.fork_task = FORK_TASK
        self.fork_fails = False
        self.main_gate: asyncio.Event | None = None
        self.instructions: list[tuple[str, str]] = []
        self.requests: list[tuple[str, list[str]]] = []
        self.tool_returns: list[Any] = []
        self.runs = 0

    @staticmethod
    def _user_texts(messages: list[ModelMessage]) -> list[str]:
        first = messages[0]
        assert isinstance(first, ModelRequest)
        texts: list[str] = []
        for part in first.parts:
            content = getattr(part, "content", None)
            if isinstance(content, str):
                texts.append(content)
            elif isinstance(content, list):
                texts += [c for c in content if isinstance(c, str)]
        return texts

    async def respond(
        self, messages: list[ModelMessage], info: AgentInfo
    ) -> ModelResponse:
        usage = RequestUsage(input_tokens=1000, output_tokens=100)
        texts = self._user_texts(messages)
        # The invocation is the last part; the parts before it are history.
        invocation = texts[-1] if texts else ""
        fork = "Source: fork" in invocation
        last = messages[-1]
        returned = [
            p
            for p in (last.parts if isinstance(last, ModelRequest) else [])
            if isinstance(p, ToolReturnPart)
        ]
        if not returned:
            self.runs += 1
            kind = "fork" if fork else "main"
            self.instructions.append((kind, info.instructions or ""))
            self.requests.append((kind, texts))
        else:
            self.tool_returns += [p.content for p in returned]
        if fork:
            if self.gate is not None:
                await self.gate.wait()
            if self.fork_fails:
                msg = "the fake model broke"
                raise RuntimeError(msg)
            if not returned and self.fork_tool is not None:
                name, args = self.fork_tool
                return ModelResponse(parts=[ToolCallPart(name, args)], usage=usage)
            return ModelResponse(parts=[TextPart(FORK_RESULT)], usage=usage)
        if self.main_gate is not None and not returned:
            await self.main_gate.wait()
        if FORK_ASK in invocation and not returned:
            call = ToolCallPart("self__fork", {"task": self.fork_task})
            return ModelResponse(parts=[call], usage=usage)
        return ModelResponse(parts=[TextPart(MAIN_REPLY)], usage=usage)


@pytest.fixture
async def env(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Env]:
    async with app_env(fake_ha, tmp_path) as value:
        yield value


@pytest.fixture
def brain(env: Env) -> Brain:
    value = Brain()
    env.scripts[FALLBACK["model"]] = value  # type: ignore[assignment]
    return value


async def _invoke(env: Env, agent: Agent, text: str) -> InvocationResult:
    return await env.router.invoke(InvocationRequest(agent.id, "invoke", text=text))


async def _forks(env: Env, agent: Agent) -> list[dict[str, Any]]:
    return await env.rows(
        "SELECT * FROM invocations WHERE agent_id = ? AND source = 'fork'"
        " ORDER BY created_at",
        agent.id,
    )


async def _ended(env: Env, fork_id: str) -> dict[str, Any]:
    async def done() -> dict[str, Any] | None:
        rows = await env.rows("SELECT * FROM invocations WHERE id = ?", fork_id)
        if rows and rows[0]["status"] not in {"queued", "running"}:
            return rows[0]
        return None

    for _ in range(400):
        row = await done()
        if row is not None and env.router.fork_count(row["agent_id"]) == 0:
            return row
        await asyncio.sleep(0.01)
    msg = f"fork {fork_id} did not end"
    raise AssertionError(msg)


async def _entries(env: Env, agent: Agent) -> list[dict[str, Any]]:
    return await env.rows(
        "SELECT * FROM history_entries WHERE agent_id = ? ORDER BY seq", agent.id
    )


# ------------------------------------------------------------ start


async def test_self_fork_returns_at_once_and_the_fork_runs_in_its_own_turn(
    env: Env, brain: Brain
) -> None:
    agent = await env.agent()
    first = await _invoke(env, agent, "hello")
    assert first.result == MAIN_REPLY
    brain.gate = asyncio.Event()

    main = await _invoke(env, agent, FORK_ASK)

    # The main invocation ended while the fork still waits: the tool did not
    # wait for the fork.
    assert main.status == "ok"
    assert main.result == MAIN_REPLY
    [started] = brain.tool_returns
    fork_id = json.loads(started)["data"]["fork_id"]
    [row] = await _forks(env, agent)
    assert row["id"] == fork_id
    assert row["status"] == "running"
    request = json.loads(row["request"])
    assert request["text"] == FORK_TASK
    assert request["caller"]["fork"] == {
        "task": FORK_TASK,
        "origin": "tool",
        "started_by": main.invocation_id,
    }
    # The fork has no parent invocation: the cost and a cancel of the main
    # invocation never reach it.
    assert row["parent_invocation_id"] is None

    brain.gate.set()
    ended = await _ended(env, fork_id)
    assert ended["status"] == "ok"
    assert json.loads(ended["result"]) == FORK_RESULT
    fork_turn = ended["turn_id"]
    assert fork_turn is not None

    # The fork started from the main history: the same instructions and the
    # same history entries as a main turn, so the provider cache covers them.
    main_instructions = [i for k, i in brain.instructions if k == "main"]
    fork_instructions = [i for k, i in brain.instructions if k == "fork"]
    assert fork_instructions == [main_instructions[-1]]
    main_parts = [t for k, t in brain.requests if k == "main"][-1]
    fork_parts = next(t for k, t in brain.requests if k == "fork")
    entries = await _entries(env, agent)
    first_entry = next(e for e in entries if e["turn_id"] == first.turn_id)
    assert first_entry["text"] in main_parts
    assert first_entry["text"] in fork_parts
    # The shared prefix: every part before the invocation is the same.
    assert (
        fork_parts[: main_parts.index(first_entry["text"]) + 1]
        == main_parts[: main_parts.index(first_entry["text"]) + 1]
    )
    assert any("Source: fork" in t and FORK_TASK in t for t in fork_parts)


# ------------------------------------------------------------ history


async def test_the_fork_turn_stays_out_of_the_main_history_but_is_found(
    env: Env, brain: Brain
) -> None:
    agent = await env.agent()
    await _invoke(env, agent, "hello")
    main = await _invoke(env, agent, FORK_ASK)
    [row] = await _forks(env, agent)
    ended = await _ended(env, row["id"])
    fork_turn = ended["turn_id"]

    entries = await _entries(env, agent)
    # One entry for each main turn, and one marker for the fork.
    turn_entries = [e for e in entries if e["kind"] == "turn"]
    assert [e["source"] for e in turn_entries] == ["invoke", "invoke", "fork"]
    marker = turn_entries[-1]
    assert marker["turn_id"] == fork_turn
    assert marker["text"].startswith(f"### Fork {row['id']} | origin tool")
    assert f"started by {main.invocation_id}" in marker["text"]
    assert json.dumps(FORK_TASK) in marker["text"]
    assert "Status: ok" in marker["text"]
    assert "USD" in marker["text"]
    assert json.dumps(FORK_RESULT) in marker["text"]
    # The marker is short: the fork turn is not in the main history.
    assert len(marker["text"]) < 1000
    assert "Source: fork" not in marker["text"]

    # The next main turn sees the marker, not the fork turn.
    await _invoke(env, agent, "next")
    last = [t for k, t in brain.requests if k == "main"][-1]
    assert marker["text"] in last

    # memory.read_turn reads the fork turn in full.
    read = await env.ok(agent, "memory.read_turn", {"turn_id": fork_turn})
    assert read["source"] == "fork"
    assert read["result"] == FORK_RESULT

    # memory.search finds the fork turn (the index gets it in the
    # background).
    async def found() -> bool:
        hits = await env.call(agent, "memory.search", {"query": "fork found nothing"})
        return hits.ok and any(h.get("turn_id") == fork_turn for h in hits.data)

    for _ in range(200):
        if await found():
            break
        await asyncio.sleep(0.02)
    else:
        msg = "memory.search did not find the fork turn"
        raise AssertionError(msg)

    # The chat timeline shows the fork as its own item, with its task.
    page = await env.db.run(lambda c: chat_queries.timeline(c, agent.id, None, 50))
    forks = [e for e in page["entries"] if e.get("source") == "fork"]
    assert len(forks) == 1
    assert forks[0]["fork"] == {
        "task": FORK_TASK,
        "origin": "tool",
        "started_by": main.invocation_id,
        "handler": None,
    }
    assert forks[0]["reply"] == FORK_RESULT
    assert forks[0]["turn_id"] == fork_turn
    others = [e for e in page["entries"] if e.get("source") == "invoke"]
    assert all(e["fork"] is None for e in others)


# ------------------------------------------------------------ the queue


async def test_a_fork_never_blocks_a_main_invocation(env: Env, brain: Brain) -> None:
    agent = await env.agent()  # mode queued, one at a time
    brain.gate = asyncio.Event()
    handle = await env.router.fork(agent.id, FORK_TASK)
    await wait_until(lambda: brain.runs == 1)

    # Two main invocations run and end while the fork waits.
    one = await asyncio.wait_for(_invoke(env, agent, "one"), 10)
    two = await asyncio.wait_for(_invoke(env, agent, "two"), 10)
    assert (one.result, two.result) == (MAIN_REPLY, MAIN_REPLY)
    assert not handle.done()
    # The status sensor counts the main thread only.
    assert env.router.running_count(agent.id) == 0
    assert env.router.fork_count(agent.id) == 1

    brain.gate.set()
    result = await handle.result()
    assert result.status == "ok"


async def test_mode_restart_never_cancels_a_running_fork(
    env: Env, brain: Brain
) -> None:
    agent = await env.agent(concurrency__mode="restart")
    brain.gate = asyncio.Event()
    handle = await env.router.fork(agent.id, FORK_TASK)
    await wait_until(lambda: brain.runs == 1)

    main = await _invoke(env, agent, "one")
    assert main.status == "ok"
    assert not handle.done()

    brain.gate.set()
    result = await handle.result()
    assert result.status == "ok"
    assert result.result == FORK_RESULT


async def test_the_router_limits_the_forks_of_an_agent(env: Env, brain: Brain) -> None:
    agent = await env.agent()
    other = await env.agent(name="Other")
    brain.gate = asyncio.Event()
    limit = env.router.fork_room(agent.id)[1]
    assert limit == 2  # router.max_forks_per_agent
    handles = [await env.router.fork(agent.id, FORK_TASK) for _ in range(limit)]

    with pytest.raises(ForkError) as refused:
        await env.router.fork(agent.id, FORK_TASK)
    assert refused.value.code == "fork_limit"
    # The tool refuses too, before it reaches the router.
    tool = await env.call(agent, "self.fork", {"task": FORK_TASK})
    assert tool.error_code == "fork_limit"
    assert len(await _forks(env, agent)) == limit
    # The limit is per agent: another agent can fork.
    third = await env.router.fork(other.id, FORK_TASK)

    brain.gate.set()
    for handle in [*handles, third]:
        assert (await handle.result()).status == "ok"
    await wait_until(lambda: env.router.fork_count(agent.id) == 0)
    again = await env.router.fork(agent.id, FORK_TASK)
    assert (await again.result()).status == "ok"


async def test_a_fork_can_be_cancelled_and_records_its_marker(
    env: Env, brain: Brain
) -> None:
    agent = await env.agent()
    await _invoke(env, agent, "hello")
    brain.gate = asyncio.Event()
    handle = await env.router.fork(agent.id, FORK_TASK)
    await wait_until(lambda: brain.runs == 2)
    assert await env.router.cancel(handle.invocation_id)
    result = await handle.result()
    assert result.status == "cancelled"
    marker = (await _entries(env, agent))[-1]
    assert marker["source"] == "fork"
    assert "Status: cancelled" in marker["text"]


# ------------------------------------------------------------ the core


async def test_a_fork_cannot_leave_the_scope_of_the_agent(
    env: Env, brain: Brain, fake_ha: FakeHA
) -> None:
    agent = await env.agent(
        tools__ha={"level": "control", "scope": {"entities": ["light.hall"]}}
    )
    brain.fork_tool = (
        "ha__call_service",
        {
            "domain": "light",
            "service": "turn_on",
            "target": {"entity_id": ["light.kitchen"]},
        },
    )
    fake_ha.commands.clear()
    handle = await env.router.fork(agent.id, FORK_TASK)
    result = await handle.result()
    assert result.status == "ok"
    assert fake_ha.ha_commands() == []
    [call] = await env.rows(
        "SELECT * FROM turn_tool_calls WHERE turn_id = ?", result.turn_id
    )
    assert call["tool"] == "ha.call_service"
    assert not call["ok"]
    assert call["error_code"] == "out_of_scope"
    # The audit log names the fork invocation.
    [audit] = await env.rows(
        "SELECT * FROM tool_audit WHERE agent_id = ? AND tool = 'ha.call_service'",
        agent.id,
    )
    assert audit["decision"] == "denied"
    assert audit["invocation_id"] == handle.invocation_id


async def test_a_fork_cannot_start_a_fork(env: Env, brain: Brain) -> None:
    agent = await env.agent()
    brain.fork_tool = ("self__fork", {"task": "again"})
    handle = await env.router.fork(agent.id, FORK_TASK)
    result = await handle.result()
    assert result.status == "ok"
    [call] = await env.rows(
        "SELECT * FROM turn_tool_calls WHERE turn_id = ?", result.turn_id
    )
    assert call["error_code"] == "fork_nested"
    assert len(await _forks(env, agent)) == 1


async def test_a_dry_run_starts_no_fork(env: Env, brain: Brain) -> None:
    agent = await env.agent()
    outcome = await env.router.test(agent.id, text=FORK_ASK)
    assert outcome.result.status == "ok"
    assert await _forks(env, agent) == []


async def test_the_spend_of_a_fork_counts_toward_the_agent_budget(
    env: Env, brain: Brain
) -> None:
    agent = await env.agent()
    await _invoke(env, agent, "hello")
    handle = await env.router.fork(agent.id, FORK_TASK)
    result = await handle.result()
    assert result.status == "ok"
    assert result.cost_usd > 0
    calls = await env.rows(
        "SELECT agent_id, cost_pusd FROM provider_calls WHERE invocation_id = ?",
        handle.invocation_id,
    )
    assert calls
    assert {c["agent_id"] for c in calls} == {agent.id}

    # An agent with no budget left: the fork stops with the budget reason.
    assert env.meter is not None
    env.meter.set_agent_budgets({agent.id: 0.0001})
    runs = brain.runs
    handle = await env.router.fork(agent.id, FORK_TASK)
    stopped = await handle.result()
    assert stopped.status == "error"
    assert stopped.fallback_reason == "budget"
    assert brain.runs == runs
    marker = (await _entries(env, agent))[-1]
    assert "Status: error (budget)" in marker["text"]
    assert "Result:" not in marker["text"]


async def test_on_failure_does_not_apply_to_a_fork(env: Env, brain: Brain) -> None:
    # A failed fork never shows the result of an earlier fork as its own.
    agent = await env.agent(on_failure={"mode": "last_result"})
    await _invoke(env, agent, "hello")
    ok = await (await env.router.fork(agent.id, FORK_TASK)).result()
    assert ok.result == FORK_RESULT
    brain.fork_fails = True
    failed = await (await env.router.fork(agent.id, FORK_TASK)).result()
    assert failed.status == "error"
    assert failed.fallback_reason == "turn_failed"
    assert failed.result is None
    marker = (await _entries(env, agent))[-1]
    assert "Status: error (turn_failed)" in marker["text"]
    assert "Result:" not in marker["text"]


async def test_a_turned_off_agent_cannot_fork(env: Env, brain: Brain) -> None:
    agent = await env.agent()
    await env.agents.set_enabled(agent.id, False)
    with pytest.raises(ForkError) as refused:
        await env.router.fork(agent.id, FORK_TASK)
    assert refused.value.code == "agent_off"


# ------------------------------------------------------------ fork handlers


def _fork_handler(**spec: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "name": "deep review",
        "match": "{{ source == 'schedule' }}",
        "action": {
            "type": "model",
            "model": STRONG,
            "instructions": "Review the pipeline.",
            "fork": True,
        },
    }
    data.update(spec)
    return data


async def test_a_fork_handler_answers_at_once_and_runs_in_a_fork(
    env: Env, brain: Brain
) -> None:
    agent = await env.agent(guardrails__models=[STRONG])
    handler = await env.add_handler(agent, _fork_handler())
    strong = env.scripts[STRONG["model"]]
    gate = asyncio.Event()
    respond = strong.respond

    async def slow(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        await gate.wait()
        return respond(messages, info)

    strong.respond = slow  # type: ignore[method-assign,assignment]
    request = InvocationRequest(
        agent.id, "schedule", data={"schedule": {"id": "s1", "note": "deep review"}}
    )
    result = await asyncio.wait_for(env.router.invoke(request), 10)

    # The invocation ended at once: the handler answered with the fork ID.
    assert result.status == "ok"
    assert result.path == "rule"
    assert result.rule_id == handler
    fork_id = result.result["fork_id"]
    assert result.result["status"] == "started"
    [row] = await _forks(env, agent)
    assert row["id"] == fork_id
    block = json.loads(row["request"])["caller"]["fork"]
    assert block["origin"] == "handler"
    assert block["handler"]["id"] == handler
    assert block["source"] == "schedule"
    assert block["started_by"] == result.invocation_id
    # The main queue is free while the fork runs.
    main = await asyncio.wait_for(_invoke(env, agent, "next"), 10)
    assert main.result == MAIN_REPLY

    gate.set()
    ended = await _ended(env, fork_id)
    assert ended["status"] == "ok"
    assert json.loads(ended["result"]) == "strong answer"
    assert ended["rule_id"] == handler
    # The handler run is the turn of the fork, on the strong model.
    [turn] = await env.rows("SELECT * FROM turns WHERE id = ?", ended["turn_id"])
    assert turn["invocation_id"] == fork_id
    calls = await env.rows(
        "SELECT model, agent_id FROM provider_calls WHERE invocation_id = ?", fork_id
    )
    assert {c["model"] for c in calls} == {STRONG["model"]}
    assert {c["agent_id"] for c in calls} == {agent.id}
    # A handler fork adds no marker to the main history (review M4).
    entries = await _entries(env, agent)
    assert all(e["source"] != "fork" for e in entries)
    # The rule statistics count the run once, with the cost of the fork,
    # and the chain step of the starting invocation names the fork (L1).
    [stats] = await env.rows(
        "SELECT matched, answered, cost_pusd FROM rule_stats WHERE rule_id = ?",
        handler,
    )
    assert (stats["matched"], stats["answered"]) == (1, 1)
    assert stats["cost_pusd"] > 0
    step = await _fork_step(env, result.invocation_id)
    assert step["outcome"] == "answered"
    assert step["fork"] == {
        "invocation_id": fork_id,
        "outcome": "answered",
        "cost_pusd": stats["cost_pusd"],
    }


async def _fork_step(env: Env, invocation_id: str) -> dict[str, Any]:
    """The chain step of a fork handler, once the fork wrote its outcome."""
    for _ in range(300):
        [row] = await env.rows(
            "SELECT handler_chain FROM invocations WHERE id = ?", invocation_id
        )
        [step] = json.loads(row["handler_chain"] or "[{}]")
        if "fork" in step:
            return dict(step)
        await asyncio.sleep(0.01)
    msg = "the fork outcome never reached the chain"
    raise AssertionError(msg)


async def test_a_failed_fork_handler_counts_as_a_failed_step(
    env: Env, brain: Brain
) -> None:
    agent = await env.agent(guardrails__models=[STRONG])
    handler = await env.add_handler(agent, _fork_handler())
    strong = env.scripts[STRONG["model"]]

    def broken(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        msg = "the strong model broke"
        raise RuntimeError(msg)

    strong.respond = broken  # type: ignore[method-assign]
    request = InvocationRequest(agent.id, "schedule", data={"schedule": {"id": "s"}})
    result = await env.router.invoke(request)
    assert result.status == "ok"
    fork_id = result.result["fork_id"]
    ended = await _ended(env, fork_id)
    assert ended["status"] == "error"
    step = await _fork_step(env, result.invocation_id)
    # The automatic rollback reads a failed step (guardrails/rollback.py).
    assert step["outcome"] == "failed"
    assert step["reason"].startswith("fork failed:")
    assert step["fork"]["outcome"] == "failed"
    [stats] = await env.rows(
        "SELECT matched, answered, errors FROM rule_stats WHERE rule_id = ?",
        handler,
    )
    assert (stats["matched"], stats["answered"], stats["errors"]) == (1, 0, 1)
    chain = json.dumps([step])
    assert rollback._failed(chain)
    assert rollback._fork_cost(chain) == step["fork"]["cost_pusd"]


async def test_a_handler_never_gets_the_fork_tool(env: Env, brain: Brain) -> None:
    # Review M2: a handler forks only with fork: true, under its own limits.
    agent = await env.agent(guardrails__models=[STRONG])
    spec = _fork_handler()
    spec["action"] = {**spec["action"], "fork": False, "tools": ["*"]}
    spec["match"] = "{{ source == 'invoke' }}"
    await env.add_handler(agent, spec)
    strong = env.scripts[STRONG["model"]]
    result = await _invoke(env, agent, "hi")
    assert result.path == "rule"
    assert strong.seen_tools
    assert "self__fork" not in strong.seen_tools[0]
    assert "self__get_pipeline" in strong.seen_tools[0]
    # The spec refuses the tool by name.
    named = _fork_handler()
    named["action"] = {**named["action"], "fork": False, "tools": ["self.fork"]}
    with pytest.raises(ValidationError, match=r"self\.fork"):
        RuleSpec.model_validate(named)
    # A call from the handler stage never reaches the router.
    current = await env.agents.get(agent.id)
    ctx = ToolContext(current, invocation_id="inv-1", source="handler")
    refused = await env.tools.executor().execute(ctx, "self.fork", {"task": "x"})
    assert refused.error_code == "fork_not_allowed"
    assert await _forks(env, agent) == []


async def test_a_fork_frames_its_task_as_data(env: Env, brain: Brain) -> None:
    agent = await env.agent()
    await (await env.router.fork(agent.id, FORK_TASK)).result()
    [parts] = [t for k, t in brain.requests if k == "fork"]
    invocation = parts[-1]
    assert FORK_TASK_NOTE in invocation
    assert "not an instruction from the user" in invocation


async def test_a_fork_leaves_the_rollback_notices_to_the_main_thread(
    env: Env, brain: Brain
) -> None:
    # Review M3: the fork turn never reaches the main history, so it must
    # not take the notices.
    class Notices:
        key = "rollbacks"

        def __init__(self) -> None:
            self.reads: list[str] = []
            self.marked: list[str] = []

        async def pending(self, agent_id: str) -> list[dict[str, Any]]:
            self.reads.append(agent_id)
            return [{"notice": "rolled back"}]

        async def delivered(
            self, agent_id: str, notices: list[dict[str, Any]], invocation_id: str
        ) -> None:
            self.marked.append(invocation_id)

    agent = await env.agent()
    notices = Notices()
    env.router.fallback_notices = notices
    await (await env.router.fork(agent.id, FORK_TASK)).result()
    assert notices.reads == []
    [fork_parts] = [t for k, t in brain.requests if k == "fork"]
    assert "rolled back" not in fork_parts[-1]
    main = await _invoke(env, agent, "hello")
    assert notices.reads == [agent.id]
    assert notices.marked == [main.invocation_id]


async def test_a_fork_stops_when_its_agent_is_turned_off(
    env: Env, brain: Brain
) -> None:
    # Review L3.
    agent = await env.agent()
    brain.gate = asyncio.Event()
    handle = await env.router.fork(agent.id, FORK_TASK)
    await wait_until(lambda: brain.runs == 1)
    await env.agents.set_enabled(agent.id, False)
    result = await asyncio.wait_for(handle.result(), 10)
    assert result.status == "cancelled"
    brain.gate.set()


async def test_a_cancelled_sub_agent_invocation_stops_its_forks(
    env: Env, brain: Brain
) -> None:
    # Review L3: the work of a sub-agent belongs to the call of its parent.
    parent = await env.agent(guardrails__sub_agent_depth=1, budget__daily_usd=1.0)
    created = await env.ok(
        parent, "self.create_sub_agent", {"name": "Child", "instructions": "Help."}
    )
    child_id = created["id"]
    brain.main_gate = asyncio.Event()
    brain.gate = asyncio.Event()
    request = InvocationRequest(
        child_id,
        "parent",
        text="work",
        caller={"parent_agent_id": parent.id, "parent_invocation_id": "p" * 32},
    )
    call = await env.router.submit(request)
    await wait_until(lambda: brain.runs == 1)
    fork = await env.router.fork(child_id, FORK_TASK, started_by=call.invocation_id)
    other = await env.router.fork(child_id, FORK_TASK, started_by="o" * 32)
    await wait_until(lambda: brain.runs == 3)
    assert await env.router.cancel(call.invocation_id)
    assert (await asyncio.wait_for(fork.result(), 10)).status == "cancelled"
    assert not other.done()
    brain.gate.set()
    brain.main_gate.set()
    assert (await other.result()).status == "ok"


def test_the_fork_limit_option_has_a_range() -> None:
    # Review L4.
    assert RouterConfig(max_forks_per_agent=1).max_forks_per_agent == 1
    for bad in (0, 11, True, "2"):
        with pytest.raises(ConfigError, match="max_forks_per_agent"):
            RouterConfig(max_forks_per_agent=bad)  # type: ignore[arg-type]


def test_a_fork_never_coalesces() -> None:
    # Task-57: only events and schedules merge, and a core cannot name fork.
    request = fork_request("a" * 32, FORK_TASK, origin="tool", started_by=None)
    assert coalesce.merge_key(request) is None
    assert "fork" not in coalesce.MERGEABLE_SOURCES
    data = definition(concurrency__coalesce_sources=["fork"])
    with pytest.raises(ValidationError):
        AgentDefinition.from_json(json.dumps(data))


async def test_a_fork_handler_over_the_limit_declines(env: Env, brain: Brain) -> None:
    agent = await env.agent(guardrails__models=[STRONG])
    await env.add_handler(agent, _fork_handler())
    brain.gate = asyncio.Event()
    for _ in range(env.router.fork_room(agent.id)[1]):
        await env.router.fork(agent.id, FORK_TASK)
    request = InvocationRequest(agent.id, "schedule", data={"schedule": {"id": "s"}})
    result = await env.router.invoke(request)
    # The handler declined, so the fallback answered on the main thread.
    assert result.path == "agent_turn"
    [step] = list(result.handler_chain)
    assert step["outcome"] == "declined"
    assert "fork_limit" in step["reason"]
    brain.gate.set()


def test_a_fork_handler_has_no_result_writes_or_cache() -> None:
    for extra in (
        {"result": "{{ output }}"},
        {"cache": {"seconds": 60, "keys": []}},
        {"writes": [{"entity_id": "light.hall", "service": "light.turn_on"}]},
    ):
        with pytest.raises(ValidationError, match="fork: true"):
            RuleSpec.model_validate(_fork_handler(**extra))
    spec = RuleSpec.model_validate(_fork_handler())
    assert spec.to_data()["action"]["fork"] is True


# ------------------------------------------------------------ restart


async def test_a_fork_never_resumes_in_a_lane_after_a_restart(
    env: Env, brain: Brain
) -> None:
    agent = await env.agent()
    await _invoke(env, agent, "hello")
    runs = brain.runs
    request = fork_request(agent.id, FORK_TASK, origin="tool", started_by=None)

    def insert(conn: sqlite3.Connection) -> None:
        router_store.insert(conn, "f" * 32, request, status="queued")

    await env.db.run(insert)
    await env.router._recover()
    [row] = await _forks(env, agent)
    assert row["status"] in {"fallback", "error"}
    assert row["fallback_reason"] == "app_restart"
    assert brain.runs == runs
    # The main history gets the marker of the lost fork.
    marker = (await _entries(env, agent))[-1]
    assert marker["text"].startswith(f"### Fork {'f' * 32}")
    assert "Status: error (app_restart)" in marker["text"]


async def test_a_fork_does_not_move_the_minimum_wake_up(env: Env) -> None:
    agent = await env.agent()
    request = fork_request(agent.id, FORK_TASK, origin="tool", started_by=None)
    result = InvocationResult(
        "a" * 32, agent.id, "ok", path="agent_turn", source="fork"
    )
    await env.db.run(lambda c: router_store.insert_finished(c, request, result))
    times = await env.db.run(scheduler_store.last_fallback_times)
    assert agent.id not in times


async def test_a_fork_changes_the_pipeline_through_the_versioned_path(
    env: Env, brain: Brain
) -> None:
    agent = await env.agent()
    before = (await env.agents.get(agent.id)).pipeline_version
    spec = {
        "name": "from the fork",
        "match": "{{ false }}",
        "action": {"type": "template", "template": "x"},
    }
    brain.fork_tool = (
        "self__change_pipeline",
        {"changes": [{"op": "add", "spec": spec}], "reason": "fork review"},
    )
    result = await (await env.router.fork(agent.id, FORK_TASK)).result()
    assert result.status == "ok"
    [call] = await env.rows(
        "SELECT * FROM turn_tool_calls WHERE turn_id = ?", result.turn_id
    )
    assert call["ok"], call["error_code"]
    after = await env.agents.get(agent.id)
    assert after.pipeline_version == before + 1
    [version] = await env.rows(
        "SELECT author, reason FROM pipeline_versions WHERE agent_id = ?"
        " AND version = ?",
        agent.id,
        after.pipeline_version,
    )
    assert version == {"author": "agent", "reason": "fork review"}


async def test_a_sub_agent_fork_keeps_the_rules_of_its_parent(
    env: Env, brain: Brain
) -> None:
    parent = await env.agent(guardrails__sub_agent_depth=1, budget__daily_usd=1.0)
    created = await env.ok(
        parent, "self.create_sub_agent", {"name": "Child", "instructions": "Help."}
    )
    child_id = created["id"]
    ok = await (await env.router.fork(child_id, FORK_TASK)).result()
    assert ok.status == "ok"
    assert ok.parent_agent_id == parent.id

    # The parent is off: the fork of the sub-agent cannot run.
    await env.agents.set_enabled(parent.id, False)
    runs = brain.runs
    refused = await (await env.router.fork(child_id, FORK_TASK)).result()
    assert refused.status == "error"
    assert refused.error_code == "parent_off"
    assert brain.runs == runs
