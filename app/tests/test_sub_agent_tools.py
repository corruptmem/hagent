"""The sub-agent tools, the sub-agent handler and the skill lineage.

Task-51.5, ADR 2026-11-22. The first part uses the tool harness: the real
sub-agent service and agents store, with a fake router. It proves that an
out-of-scope call never reaches the sub-agent service, the router, HA or a
store. The second part runs the app of ``test_handlers.py`` (fake chat
models behind the real meter) end to end.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.guardrails.runtime import guarded, start_invocation
from hagent_app.router.models import InvocationRequest
from hagent_app.subagents.service import SubAgentError
from helpers.fake_ha import FakeHA
from helpers.tools import Harness, harness
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo
from test_handlers import (
    FALLBACK,
    FALLBACK_ANSWER,
    STRONG,
    Env,
    Script,
    _model_spec,
    app_env,
)

REVIEWER = {"provider": "openrouter", "model": "x/review"}
PARENT = {
    "tools__self": True,
    "guardrails__sub_agent_depth": 1,
    "guardrails__models": [STRONG],
    "budget__daily_usd": 1.0,
}


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        yield value


async def _ok(h: Harness, agent: Agent, tool: str, args: dict[str, Any]) -> Any:
    result = await h.call(agent, tool, args)
    assert result.ok, (tool, result.error_code, result.error)
    return result.data


async def _create(h: Harness, parent: Agent, name: str = "Helper") -> Agent:
    data = await _ok(
        h,
        parent,
        "self.create_sub_agent",
        {"name": name, "instructions": "Check the lights."},
    )
    found = await h.agents.reader.get(data["id"])
    assert found is not None
    return found


# ------------------------------------------------------------ tools


async def test_a_parent_manages_its_sub_agents(h: Harness) -> None:
    parent = await h.agent(name="Parent", **PARENT)
    created = await _ok(
        h,
        parent,
        "self.create_sub_agent",
        {
            "name": "Helper",
            "instructions": "Check the lights.",
            "model": STRONG,
            "skills": [{"name": "lights"}],
            "core": {"budget": {"max_tool_calls": 5}},
        },
    )
    assert created["model"] == {**STRONG, "reasoning_effort": None}
    assert created["sub_agent_depth"] == 0
    child = await h.agents.reader.get(created["id"])
    assert child is not None
    assert child.parent_agent_id == parent.id
    assert child.definition.budget.max_tool_calls == 5
    assert child.definition.instructions == "Check the lights."
    listed = await _ok(h, parent, "self.list_sub_agents", {})
    assert [a["name"] for a in listed["sub_agents"]] == ["Helper"]

    changed = await _ok(
        h,
        parent,
        "self.update_sub_agent",
        {"sub_agent": "Helper", "instructions": "Check the heating.", "enabled": False},
    )
    assert changed["enabled"] is False
    child = await h.agents.reader.get(child.id)
    assert child is not None
    assert child.definition.instructions == "Check the heating."

    deleted = await _ok(h, parent, "self.delete_sub_agent", {"sub_agent": child.id})
    assert deleted == {"deleted": [child.id]}
    assert await h.agents.reader.get(child.id) is None


async def test_a_message_reaches_the_sub_agent_with_the_parent_link(
    h: Harness,
) -> None:
    parent = await h.agent(name="Parent", **PARENT)
    child = await _create(h, parent)
    assert h.sub_router is not None
    answer = await _ok(
        h,
        parent,
        "self.message_sub_agent",
        {"sub_agent": "Helper", "text": "Is the hall light on?", "data": {"n": 1}},
    )
    assert answer["status"] == "ok"
    assert answer["result"] == {"echo": "Is the hall light on?"}
    [(request, _guard)] = h.sub_router.submitted
    assert request.agent_id == child.id
    assert request.source == "parent"
    assert request.caller == {
        "parent_agent_id": parent.id,
        "parent_invocation_id": "inv-1",
    }
    assert dict(request.data) == {"n": 1}
    invocation = answer["invocation_id"]
    result = await _ok(
        h, parent, "self.sub_agent_result", {"invocation_id": invocation}
    )
    assert result["result"] == answer["result"]
    trace = await _ok(h, parent, "self.sub_agent_trace", {"invocation_id": invocation})
    assert trace["agent_id"] == child.id
    assert trace["request"]["text"] == "Is the hall light on?"


async def test_a_dry_run_creates_and_sends_nothing(h: Harness) -> None:
    parent = await h.agent(name="Parent", **PARENT)
    child = await _create(h, parent)
    h.reset()
    for tool, args in (
        ("self.create_sub_agent", {"name": "Other", "instructions": "x"}),
        ("self.message_sub_agent", {"sub_agent": child.id, "text": "hi"}),
        ("self.delete_sub_agent", {"sub_agent": child.id}),
    ):
        result = await h.call(parent, tool, args, dry_run=True)
        assert result.ok, (tool, result.error)
    assert h.store_calls() == []
    assert [a.id for a in await h.agents.reader.sub_agents(parent.id)] == [child.id]


async def test_the_tools_need_a_core_that_allows_sub_agents(h: Harness) -> None:
    flat = await h.agent(name="Flat", tools__self=True)
    result = await h.call(
        flat, "self.create_sub_agent", {"name": "A", "instructions": "x"}
    )
    assert result.error_code == "tool_off"
    assert h.store_calls() == []


@dataclass(frozen=True)
class Case:
    """One out-of-scope call of a sub-agent tool."""

    label: str
    tool: str
    args: dict[str, Any]
    code: str
    # Which agent calls: "parent", "child" (a sub-agent at the end of the
    # depth) or "middle" (a sub-agent that has a sub-agent of its own).
    caller: str = "parent"
    extra: dict[str, Any] = field(default_factory=dict)


CASES = [
    # Targets that are not a live sub-agent of the caller.
    Case(
        "self",
        "self.update_sub_agent",
        {"sub_agent": "$self", "instructions": "x"},
        "not_a_sub_agent",
    ),
    Case(
        "own parent",
        "self.update_sub_agent",
        {"sub_agent": "$deep", "instructions": "x"},
        "not_a_sub_agent",
        caller="middle",
    ),
    Case(
        "other's child",
        "self.update_sub_agent",
        {"sub_agent": "$foreign", "instructions": "x"},
        "not_a_sub_agent",
    ),
    Case(
        "grandchild",
        "self.delete_sub_agent",
        {"sub_agent": "$grandchild"},
        "not_a_sub_agent",
    ),
    Case(
        "unknown", "self.delete_sub_agent", {"sub_agent": "nobody"}, "not_a_sub_agent"
    ),
    Case(
        "message other's child",
        "self.message_sub_agent",
        {"sub_agent": "$foreign", "text": "hi"},
        "not_a_sub_agent",
    ),
    Case(
        "message own parent",
        "self.message_sub_agent",
        {"sub_agent": "$deep", "text": "hi"},
        "not_a_sub_agent",
        caller="middle",
    ),
    Case(
        "result of other's child",
        "self.sub_agent_result",
        {"invocation_id": "$foreign_invocation"},
        "not_a_sub_agent",
    ),
    Case(
        "trace of other's child",
        "self.sub_agent_trace",
        {"invocation_id": "$foreign_invocation"},
        "not_a_sub_agent",
    ),
    Case(
        "result unknown",
        "self.sub_agent_result",
        {"invocation_id": "0" * 32},
        "not_a_sub_agent",
    ),
    # Cores that pass the caller's core.
    Case(
        "manage group",
        "self.create_sub_agent",
        {"name": "A", "instructions": "x", "core": {"tools": {"manage": True}}},
        "exceeds_parent",
    ),
    Case(
        "ha scope",
        "self.create_sub_agent",
        {
            "name": "A",
            "instructions": "x",
            "core": {"tools": {"ha": {"level": "admin"}}},
        },
        "exceeds_parent",
    ),
    Case(
        "model",
        "self.create_sub_agent",
        {
            "name": "A",
            "instructions": "x",
            "model": {"provider": "openai", "model": "gpt-other"},
        },
        "exceeds_parent",
    ),
    Case(
        "depth",
        "self.create_sub_agent",
        {
            "name": "A",
            "instructions": "x",
            "core": {"guardrails": {"sub_agent_depth": 1}},
        },
        "exceeds_parent",
    ),
    Case(
        "budget",
        "self.create_sub_agent",
        {"name": "A", "instructions": "x", "core": {"budget": {"daily_usd": 5}}},
        "exceeds_parent",
    ),
    Case(
        "widen on update",
        "self.update_sub_agent",
        {
            "sub_agent": "$child",
            "core": {"tools": {"sandbox": True, "workspace": True}},
        },
        "exceeds_parent",
    ),
    # A sub-agent at the end of the depth has no sub-agent tools.
    Case(
        "child creates",
        "self.create_sub_agent",
        {"name": "A", "instructions": "x"},
        "tool_off",
        caller="child",
    ),
    Case(
        "bad core",
        "self.create_sub_agent",
        {"name": "A", "instructions": "x", "core": {"budget": {"max_tool_calls": 0}}},
        "invalid_arguments",
    ),
]


async def _world(h: Harness) -> dict[str, Any]:
    """A parent with a child (depth 1), and another agent with a child."""
    parent = await h.agent(name="Parent", **PARENT)
    child = await _create(h, parent, "Child")
    foreign_parent = await h.agent(name="Foreign", **PARENT)
    foreign = await _create(h, foreign_parent, "Foreign child")
    # A grandchild under a depth-2 parent of its own.
    deep = await h.agent(name="Deep", **{**PARENT, "guardrails__sub_agent_depth": 2})
    middle = await _create(h, deep, "Middle")
    grandchild = await _create(h, middle, "Grandchild")
    assert h.sub_router is not None
    handle = await h.sub_router.submit(
        InvocationRequest(foreign.id, "parent", text="x")
    )
    return {
        "parent": parent,
        "child": child,
        "deep": deep,
        "middle": middle,
        "$deep": deep.id,
        "$self": parent.id,
        "$parent": parent.id,
        "$child": child.id,
        "$foreign": foreign.id,
        "$grandchild": grandchild.id,
        "$foreign_invocation": handle.invocation_id,
    }


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.label)
async def test_an_out_of_scope_call_never_reaches_the_service(
    h: Harness, case: Case
) -> None:
    world = await _world(h)
    caller: Agent = world[case.caller]
    if case.label == "grandchild":
        caller = world["deep"]
    args = {
        k: world.get(v, v) if isinstance(v, str) else v for k, v in case.args.items()
    }
    before = {a.id: a.version for a in await h.agents.list_agents()}
    h.reset()
    result = await h.call(caller, case.tool, args)
    assert not result.ok
    assert result.error_code == case.code, result.error
    assert h.store_calls() == []
    assert h.ha.ha_commands() == []
    # No agent changed, appeared or went.
    assert {a.id: a.version for a in await h.agents.list_agents()} == before
    entry = (await h.audit.entries(caller.id))[0]
    assert (entry.decision, entry.reason_code, entry.tool) == (
        "denied",
        case.code,
        case.tool,
    )


@pytest.mark.parametrize("target", ["$foreign", "$self", "nobody"])
async def test_a_sub_agent_handler_must_name_an_own_sub_agent(
    h: Harness, target: str
) -> None:
    """``self.create`` and ``self.change_pipeline`` check the target."""
    world = await _world(h)
    parent: Agent = world["parent"]
    spec = {
        "name": "ask",
        "match": "{{ true }}",
        "action": {"type": "sub_agent", "sub_agent": world.get(target, target)},
    }
    for tool, args in (
        ("self.create", {"kind": "rule", "spec": spec}),
        (
            "self.change_pipeline",
            {"changes": [{"op": "add", "spec": spec}], "reason": "test"},
        ),
    ):
        h.reset()
        result = await h.call(parent, tool, args)
        assert result.error_code == "not_a_sub_agent", (tool, result.error)
        assert h.store_calls() == []
        entry = (await h.audit.entries(parent.id))[0]
        assert (entry.decision, entry.reason_code) == ("denied", "not_a_sub_agent")
    # The own sub-agent passes the check.
    h.reset()
    own = {**spec, "action": {"type": "sub_agent", "sub_agent": "Child"}}
    created = await h.call(parent, "self.create", {"kind": "rule", "spec": own})
    assert created.ok, created.error


async def test_the_store_refuses_a_core_that_passes_a_narrowed_parent(
    h: Harness,
) -> None:
    """The tool checks the snapshot; the store checks the current parent."""
    parent = await h.agent(name="Parent", **PARENT)
    child = await _create(h, parent)
    # The user narrows the parent after the snapshot of the invocation.
    narrow = parent.definition.to_data()
    narrow["guardrails"]["max_model_calls"] = 2
    await h.agents.update(parent.id, AgentDefinition.from_json(json.dumps(narrow)))
    result = await h.call(
        parent, "self.update_sub_agent", {"sub_agent": child.id, "instructions": "y"}
    )
    assert result.error_code == "definition_invalid"
    assert result.error is not None
    assert "guardrails.max_model_calls" in result.error


# ------------------------------------------------------------ the app


@pytest.fixture
async def env(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Env]:
    async with app_env(fake_ha, tmp_path) as value:
        yield value


async def _app_child(env: Env, parent: Agent, name: str = "Helper") -> Agent:
    data = await env.ok(
        parent,
        "self.create_sub_agent",
        {"name": name, "instructions": "Answer for the parent."},
    )
    return await env.agents.get(data["id"])


async def test_a_message_runs_the_sub_agent_and_counts_toward_the_parent(
    env: Env,
) -> None:
    parent = await env.agent(**PARENT)
    child = await _app_child(env, parent)
    answer = await env.ok(
        parent, "self.message_sub_agent", {"sub_agent": child.id, "text": "hello"}
    )
    assert (answer["status"], answer["path"]) == ("ok", "agent_turn")
    assert answer["result"] == FALLBACK_ANSWER
    [row] = await env.rows(
        "SELECT agent_id, source, parent_invocation_id FROM invocations WHERE id = ?",
        answer["invocation_id"],
    )
    assert row == {
        "agent_id": child.id,
        "source": "parent",
        "parent_invocation_id": "inv-1",
    }
    calls = await env.rows("SELECT agent_id, cost_pusd FROM provider_calls")
    assert {c["agent_id"] for c in calls} == {child.id}
    assert env.meter is not None
    spent = (await env.meter.budget_state(parent.id)).spent_usd
    assert spent > 0
    assert spent == (await env.meter.budget_state(child.id)).spent_usd
    trace = await env.ok(
        parent, "self.sub_agent_trace", {"invocation_id": answer["invocation_id"]}
    )
    [turn] = trace["turns"]
    assert turn["result"] == FALLBACK_ANSWER
    assert trace["source"] == "parent"


def _sub_agent_spec(child: Agent, **action: Any) -> dict[str, Any]:
    spec_action = {
        "type": "sub_agent",
        "sub_agent": child.name,
        "text": "{{ data.text }}",
    }
    spec_action.update(action)
    return {
        "name": "ask the helper",
        "match": "{{ source == 'invoke' }}",
        "action": spec_action,
    }


async def test_a_sub_agent_handler_answers_for_the_parent(env: Env) -> None:
    parent = await env.agent(**PARENT)
    child = await _app_child(env, parent)
    handler = await env.add_handler(parent, _sub_agent_spec(child))
    result = await env.invoke(parent, "is it warm?")
    assert (result.status, result.path, result.rule_id) == ("ok", "rule", handler)
    assert result.result == FALLBACK_ANSWER
    [step] = list(result.handler_chain)
    assert (step["type"], step["outcome"]) == ("sub_agent", "answered")
    [sub] = await env.rows(
        "SELECT agent_id, parent_invocation_id, request FROM invocations WHERE id = ?",
        step["invocation_id"],
    )
    assert sub["agent_id"] == child.id
    assert sub["parent_invocation_id"] == result.invocation_id
    assert json.loads(sub["request"])["text"] == "is it warm?"
    # The handler statistics hold the cost of the sub-agent.
    [stats] = await env.rows(
        "SELECT answered, cost_pusd FROM rule_stats WHERE rule_id = ?", handler
    )
    assert stats["answered"] == 1
    assert stats["cost_pusd"] > 0
    # The parent's own fallback model never ran a turn for the parent.
    turns = await env.rows("SELECT agent_id FROM turns")
    assert {t["agent_id"] for t in turns} == {child.id}


async def test_a_failed_sub_agent_passes_on_to_the_next_handler(env: Env) -> None:
    parent = await env.agent(**PARENT)
    child = await _app_child(env, parent)
    await env.add_handler(parent, _sub_agent_spec(child))
    await env.add_handler(
        parent,
        {
            "name": "second",
            "match": "{{ source == 'invoke' }}",
            "action": {"type": "template", "template": "second"},
        },
    )
    await env.ok(
        parent, "self.update_sub_agent", {"sub_agent": child.id, "enabled": False}
    )
    result = await env.invoke(parent)
    assert (result.path, result.result) == ("rule", "second")
    failed, answered = result.handler_chain
    assert failed["outcome"] == "failed"
    assert "agent_off" in failed["reason"]
    assert answered["outcome"] == "answered"


async def test_a_failed_sub_agent_goes_at_the_end_to_the_parent_fallback(
    env: Env,
) -> None:
    parent = await env.agent(**PARENT)
    child = await _app_child(env, parent)
    await env.add_handler(parent, _sub_agent_spec(child))
    await env.ok(
        parent, "self.update_sub_agent", {"sub_agent": child.id, "enabled": False}
    )
    result = await env.invoke(parent)
    assert (result.path, result.result) == ("agent_turn", FALLBACK_ANSWER)
    [step] = list(result.handler_chain)
    assert step["outcome"] == "failed"
    # The parent's fallback got the reason.
    turns = await env.rows("SELECT input FROM turns WHERE agent_id = ?", parent.id)
    data = json.loads(turns[0]["input"])["data"]
    assert data["_pipeline"]["handlers"][0]["type"] == "sub_agent"


async def test_a_handler_whose_sub_agent_is_gone_fails(env: Env) -> None:
    parent = await env.agent(**PARENT)
    child = await _app_child(env, parent)
    await env.add_handler(parent, _sub_agent_spec(child))
    await env.ok(parent, "self.delete_sub_agent", {"sub_agent": child.id})
    result = await env.invoke(parent)
    assert (result.path, result.result) == ("agent_turn", FALLBACK_ANSWER)
    [step] = list(result.handler_chain)
    assert step["outcome"] == "failed"
    assert "not_a_sub_agent" in step["reason"]


async def test_handler_calls_of_a_sub_agent_count_toward_the_parent_invocation(
    env: Env,
) -> None:
    parent = await env.agent(
        tools__self=True,
        guardrails__sub_agent_depth=1,
        guardrails__models=[STRONG, REVIEWER],
        # One call for the first handler, one for the message to the
        # sub-agent: the sub-agent's own handler call is the third.
        guardrails__max_model_calls=2,
        budget__daily_usd=1.0,
    )
    child = await _app_child(env, parent)
    # The parent's first handler uses the one model call and declines.
    env.scripts[REVIEWER["model"]] = Script(final=("decline", {"reason": "not sure"}))
    await env.add_handler(parent, {**_model_spec(model=REVIEWER), "name": "first"})
    await env.add_handler(parent, _sub_agent_spec(child))
    # The sub-agent answers with a model-call handler of its own.
    await env.add_handler(child, {**_model_spec(), "match": "{{ source == 'parent' }}"})
    result = await env.invoke(parent)
    declined, answered = result.handler_chain
    assert declined["outcome"] == "declined"
    assert answered["outcome"] == "answered"
    # The sub-agent's handler hit the parent's limit and never called its
    # model; the sub-agent's own fallback answered.
    assert env.scripts[STRONG["model"]].runs == 0
    assert result.result == FALLBACK_ANSWER
    trace = await env.ok(
        parent, "self.sub_agent_trace", {"invocation_id": answered["invocation_id"]}
    )
    [step] = trace["handler_chain"]
    assert step["outcome"] == "failed"
    assert "model_call_limit" in step["reason"]
    assert "parent" in step["reason"]


async def test_a_sub_agent_beyond_its_narrowed_parent_does_not_run(env: Env) -> None:
    parent = await env.agent(**PARENT)
    child = await _app_child(env, parent)
    # The user removes gpt-strong from the parent; the child still lists it.
    data = parent.definition.to_data()
    data["guardrails"]["models"] = []
    await env.agents.update(parent.id, AgentDefinition.from_json(json.dumps(data)))
    answer = await env.ok(
        parent, "self.message_sub_agent", {"sub_agent": child.id, "text": "hi"}
    )
    assert answer["status"] == "error"
    assert answer["error"]["code"] == "exceeds_parent"
    assert "guardrails.models" in answer["error"]["message"]
    assert await env.rows("SELECT id FROM provider_calls") == []


async def test_an_invocation_never_runs_under_the_guard_of_its_sender(
    env: Env,
) -> None:
    """A task copies the context; the router drops the guard of the sender.

    The sender's guard allows no model calls and is current while it
    submits, as in a handler stage. The other agent's fallback turn runs
    with no guard, so its chat call must not meet the sender's limit.
    """
    sender = await env.agent(name="Sender", guardrails__max_model_calls=0)
    other = await env.agent(name="Other")
    with guarded(sender.id, sender.definition):
        result = await env.router.invoke(
            InvocationRequest(other.id, "invoke", text="hi")
        )
    assert (result.status, result.result) == ("ok", FALLBACK_ANSWER)


async def test_a_sub_agent_sees_the_skills_of_its_parent(env: Env) -> None:
    parent = await env.agent(**PARENT, tools__skill=True)
    child = await _app_child(env, parent)
    await env.ok(
        parent,
        "skill.write",
        {
            "name": "hall-lights",
            "description": "How to read the hall lights.",
            "instructions": "Read light.hall first.",
        },
    )
    assert env.skills is not None
    seen = await env.skills.library().visible(child.id)
    assert [(s.skill.name, s.relation) for s in seen] == [("hall-lights", "parent")]
    # Another agent does not see it.
    other = await env.agent(name="Other")
    assert await env.skills.library().visible(other.id) == []


# ------------------------------------------------------------ review round


async def test_an_empty_limit_in_a_core_patch_takes_the_parents_value(
    h: Harness,
) -> None:
    parent = await h.agent(name="Parent", **PARENT, guardrails__max_model_calls=4)
    data = await _ok(
        h,
        parent,
        "self.create_sub_agent",
        {
            "name": "Helper",
            "instructions": "x",
            "core": {"guardrails": {"max_model_calls": None}},
        },
    )
    child = await h.agents.reader.get(data["id"])
    assert child is not None
    assert child.definition.guardrails.max_model_calls == 4


async def test_each_message_counts_toward_the_call_limit_of_the_parent(
    h: Harness,
) -> None:
    parent = await h.agent(name="Parent", **PARENT, guardrails__max_model_calls=1)
    child = await _create(h, parent)
    # The test task is the parent invocation.
    guard = start_invocation(parent.id, parent.definition)
    await _ok(h, parent, "self.message_sub_agent", {"sub_agent": child.id, "text": "a"})
    assert guard.model_calls == 1
    h.reset()
    refused = await h.call(
        parent, "self.message_sub_agent", {"sub_agent": child.id, "text": "b"}
    )
    assert refused.error_code == "guardrail"
    assert h.sub_router is not None
    assert h.sub_router.submitted == []


class GatedScript(Script):
    """A fake chat model that waits for ``release`` in each run."""

    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def respond(  # type: ignore[override]
        self, messages: list[ModelMessage], info: AgentInfo
    ) -> ModelResponse:
        self.started.set()
        await self.release.wait()
        return Script.respond(self, messages, info)


async def _status(env: Env, agent: Agent) -> list[str]:
    rows = await env.rows("SELECT status FROM invocations WHERE agent_id = ?", agent.id)
    return [r["status"] for r in rows]


async def test_a_cancelled_parent_cancels_its_sub_agent(env: Env) -> None:
    gate = GatedScript()
    env.scripts[FALLBACK["model"]] = gate
    parent = await env.agent(**PARENT)
    child = await _app_child(env, parent)
    await env.add_handler(parent, _sub_agent_spec(child))
    handle = await env.router.submit(InvocationRequest(parent.id, "invoke", text="hi"))
    await asyncio.wait_for(gate.started.wait(), 10)
    assert await _status(env, child) == ["running"]
    assert await env.router.cancel(handle.invocation_id)
    result = await handle.result()
    assert result.status == "cancelled"
    gate.release.set()

    async def cancelled() -> bool:
        return await _status(env, child) == ["cancelled"]

    for _ in range(100):
        if await cancelled():
            break
        await asyncio.sleep(0.05)
    assert await _status(env, child) == ["cancelled"]


async def test_a_cancelled_parent_cancels_the_grandchild(env: Env) -> None:
    gate = GatedScript()
    env.scripts[FALLBACK["model"]] = gate
    parent = await env.agent(**{**PARENT, "guardrails__sub_agent_depth": 2})
    data = await env.ok(
        parent,
        "self.create_sub_agent",
        {
            "name": "Middle",
            "instructions": "x",
            "core": {"guardrails": {"sub_agent_depth": 1}},
        },
    )
    middle = await env.agents.get(data["id"])
    grandchild = await _app_child(env, middle, "Bottom")
    await env.add_handler(parent, _sub_agent_spec(middle))
    await env.add_handler(
        middle,
        {**_sub_agent_spec(grandchild), "match": "{{ source == 'parent' }}"},
    )
    handle = await env.router.submit(InvocationRequest(parent.id, "invoke", text="hi"))
    await asyncio.wait_for(gate.started.wait(), 10)
    assert await _status(env, grandchild) == ["running"]
    await env.router.cancel(handle.invocation_id)
    assert (await handle.result()).status == "cancelled"
    gate.release.set()
    for _ in range(100):
        if await _status(env, grandchild) == ["cancelled"]:
            break
        await asyncio.sleep(0.05)
    assert await _status(env, grandchild) == ["cancelled"]
    assert await _status(env, middle) == ["cancelled"]


class TimedOutRunner:
    """A sub-agent runner whose call times out after the sub-agent wrote."""

    def __init__(self, written: list[str]) -> None:
        self.written = written

    async def call(self, *_args: object, **_kwargs: object) -> object:
        raise SubAgentError("timeout", "no result in time", invocation_id="i" * 32)

    async def ha_writes(self, invocation_id: str) -> list[str]:
        assert invocation_id == "i" * 32
        return self.written


@pytest.mark.parametrize("written", [["ha.call_service"], []])
async def test_a_timeout_after_a_write_stops_the_chain(
    env: Env, written: list[str]
) -> None:
    parent = await env.agent(**PARENT)
    child = await _app_child(env, parent)
    await env.add_handler(parent, _sub_agent_spec(child))
    await env.add_handler(
        parent,
        {
            "name": "second",
            "match": "{{ source == 'invoke' }}",
            "action": {"type": "template", "template": "second"},
        },
    )
    assert env.backtest.rules is not None
    env.backtest.rules.engine.sub_agents = TimedOutRunner(written)  # type: ignore[assignment]
    result = await env.invoke(parent)
    first = result.handler_chain[0]
    assert first["outcome"] == "failed"
    assert first["invocation_id"] == "i" * 32
    if written:
        # The chain stopped: the second handler did not answer.
        assert len(result.handler_chain) == 1
        assert "already wrote ha.call_service" in first["reason"]
        assert result.path == "agent_turn"
    else:
        assert (result.path, result.result) == ("rule", "second")


async def test_a_dry_run_never_reaches_a_sub_agent_or_ha(
    env: Env, fake_ha: FakeHA
) -> None:
    parent = await env.agent(**PARENT)
    child = await _app_child(env, parent)
    env.scripts[FALLBACK["model"]] = Script(
        tool=("self__message_sub_agent", {"sub_agent": child.id, "text": "x"})
    )
    fake_ha.commands.clear()
    outcome = await env.router.test(parent.id, text="hi")
    assert outcome.result.status == "ok"
    assert outcome.record is not None
    [call] = outcome.record.tool_call_records
    assert call.tool == "self.message_sub_agent"
    assert call.ok
    assert await _status(env, child) == []
    assert fake_ha.ha_commands() == []
