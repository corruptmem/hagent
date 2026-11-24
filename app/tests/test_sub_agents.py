"""Sub-agents under the guardrails of their parent (task-51.5).

ADR 2026-11-22. The tests prove:

- the core of a sub-agent never passes the core of an ancestor: the pure
  check (``agents/bounds.py``), every write path of the agents store, and
  the router at the start of each invocation;
- the guards nest: a call of a sub-agent passes the allowlist, the price
  limits and the call count of each ancestor guard, and the chain depth
  carries across sub-agents;
- the spend of a sub-agent counts toward the budget of each ancestor;
- an invocation task never inherits the guard of the task that submitted
  it.

The tools, the handler and the skills are in ``test_sub_agent_tools.py``.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import AgentService
from hagent_app.agents.bounds import (
    MAX_SUB_AGENTS,
    bound_errors,
    child_definition_data,
    inherit_limits,
    merge_core,
)
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import DefinitionInvalidError, SubAgentLimitError
from hagent_app.agents.service import AgentReader
from hagent_app.guardrails.runtime import (
    GuardrailError,
    InvocationGuard,
    clear_context,
    current_guard,
    guarded,
)
from hagent_app.http import ChangeEvents
from hagent_app.providers import BudgetExceededError, CallSpec, TokenUsage
from hagent_app.providers.prices import PriceTable
from hagent_app.storage import Database
from helpers.agents import definition
from helpers.providers_env import ProvidersEnv
from pydantic import ValidationError

StartEnv = Callable[..., Awaitable[ProvidersEnv]]

STRONG = {"provider": "openai", "model": "gpt-strong"}
PRICES = PriceTable(
    {
        "openai:gpt-5-mini": {"input": 0.25, "output": 2.0},
        "openai:gpt-strong": {"input": 5.0, "output": 20.0},
    }
)
ESTIMATE = TokenUsage(input_tokens=1000)


def _defn(**changes: Any) -> AgentDefinition:
    return AgentDefinition.from_json(json.dumps(definition(**changes)))


def _child(parent: AgentDefinition, **changes: Any) -> AgentDefinition:
    """The default sub-agent core of ``parent``, with changes."""
    data = child_definition_data(parent, None)
    data["name"] = "Child"
    for key, value in changes.items():
        target = data
        *parents, last = key.split("__")
        for part in parents:
            target = target.setdefault(part, {})
        target[last] = value
    return AgentDefinition.model_validate(data, strict=False, by_alias=True)


CONTROL_HALL = {"level": "control", "scope": {"entities": ["light.hall"]}}

PARENT = _defn(
    name="Parent",
    tools__self=True,
    tools__workspace=True,
    tools__ha={
        "level": "control",
        "scope": {"entities": ["light.hall"], "domains": ["sensor"]},
        "services": ["light.turn_on"],
    },
    outputs=["input_number.target"],
    guardrails__sub_agent_depth=2,
    guardrails__max_model_calls=4,
    guardrails__models=[{**STRONG, "max_input_usd_per_mtok": 6}],
    budget__daily_usd=1.0,
    approval__tools=["self.create"],
    approval__services=["light.turn_on"],
)


# ------------------------------------------------------------ bounds


def test_the_default_sub_agent_core_stays_inside_the_parent() -> None:
    child = _child(PARENT)
    assert bound_errors(child, PARENT) == []
    assert child.guardrails.sub_agent_depth == 1
    assert child.tools.manage is False
    assert child.outputs == ()
    assert child.wake_up.min_interval_seconds is None
    # The approval rules of the parent stay.
    assert child.approval.tools == ("self.create",)


WIDER: list[tuple[str, dict[str, Any], str]] = [
    ("tool group", {"tools__sandbox": True, "tools__workspace": True}, "tools.sandbox"),
    ("manage", {"tools__manage": True}, "tools.manage"),
    ("assist", {"assist__enabled": True}, "assist.enabled"),
    (
        "ha level",
        {"tools__ha": {"level": "admin"}, "approval__services": []},
        "tools.ha.level",
    ),
    (
        "ha entity",
        {
            "tools__ha": {
                "level": "read",
                "scope": {"entities": ["light.kitchen"]},
            }
        },
        "tools.ha.scope.entities.0",
    ),
    (
        "ha all",
        {"tools__ha": {"level": "read", "scope": {"all": True}}},
        "tools.ha.scope.all",
    ),
    (
        "service",
        {
            "tools__ha": {
                "level": "control",
                "scope": {"entities": ["light.hall"]},
                "services": ["light.turn_off"],
            }
        },
        "tools.ha.services.0",
    ),
    ("output", {"outputs": ["input_number.other"]}, "outputs.0"),
    ("input", {"inputs__entities": ["climate.lounge"]}, "inputs.entities.0"),
    (
        "store",
        {"knowledge": [{"store_id": "a" * 32, "access": "read"}]},
        "knowledge.0.store_id",
    ),
    (
        "fallback model",
        {"models__chat": {"provider": "openai", "model": "gpt-other"}},
        "models.chat",
    ),
    (
        "price limit",
        {"guardrails__models": [{**STRONG, "max_input_usd_per_mtok": 9}]},
        "guardrails.models.0.max_input_usd_per_mtok",
    ),
    (
        "no price limit",
        {"guardrails__models": [STRONG]},
        "guardrails.models.0.max_input_usd_per_mtok",
    ),
    ("model calls", {"guardrails__max_model_calls": 5}, "guardrails.max_model_calls"),
    ("depth", {"guardrails__sub_agent_depth": 2}, "guardrails.sub_agent_depth"),
    ("budget", {"budget__daily_usd": 2.0}, "budget.daily_usd"),
    (
        "no budget",
        {"budget__daily_usd": None, "guardrails__sub_agent_depth": 0},
        "budget.daily_usd",
    ),
    ("approval", {"approval__tools": []}, "approval.tools"),
    ("schedules", {"scheduling__max_schedules": 50}, "scheduling.max_schedules"),
    # An empty control list permits every service that is not indirect.
    (
        "empty services",
        {"tools__ha": {**CONTROL_HALL, "services": []}},
        "tools.ha.services",
    ),
    (
        "service wildcard",
        {"tools__ha": {**CONTROL_HALL, "services": ["light.*"]}},
        "tools.ha.services.0",
    ),
    # A read child has the built-in response-only services.
    (
        "read under a services list",
        {"tools__ha": {"level": "read", "scope": {"entities": ["light.hall"]}}},
        "tools.ha.level",
    ),
    ("workspace quota", {"workspace__quota_mb": 10_000}, "workspace.quota_mb"),
    (
        "rollback off",
        {"guardrails__rollback__enabled": False},
        "guardrails.rollback.enabled",
    ),
    (
        "rollback looser",
        {"guardrails__rollback__max_cost_ratio": 5},
        "guardrails.rollback.max_cost_ratio",
    ),
    ("parallel", {"concurrency__mode": "parallel"}, "concurrency.mode"),
    ("queue", {"concurrency__queue_size": 50}, "concurrency.queue_size"),
    (
        "wake-up",
        {"wake_up__min_interval_seconds": 3600},
        "wake_up.min_interval_seconds",
    ),
    (
        "debounce",
        {"scheduling__debounce_seconds": 1},
        "scheduling.debounce_seconds",
    ),
]


@pytest.mark.parametrize(("label", "changes", "loc"), WIDER, ids=[w[0] for w in WIDER])
def test_a_wider_sub_agent_core_is_refused(
    label: str, changes: dict[str, Any], loc: str
) -> None:
    child = _child(PARENT, **changes)
    errors = bound_errors(child, PARENT)
    assert loc in {".".join(str(p) for p in e["loc"]) for e in errors}, (label, errors)
    assert {e["type"] for e in errors} == {"exceeds_parent"}


def test_an_entity_in_a_domain_of_the_parent_is_inside() -> None:
    child = _child(
        PARENT,
        tools__ha={
            "level": "control",
            "scope": {"entities": ["sensor.hall"]},
            "services": ["light.turn_on"],
        },
    )
    assert bound_errors(child, PARENT) == []


@pytest.mark.parametrize(
    ("parent_services", "child_services", "ok"),
    [
        # An empty parent list permits every service that is not indirect.
        ([], ["light.turn_on", "switch.*"], True),
        ([], [], True),
        ([], ["script.turn_on"], False),
        (["light.*"], ["light.*", "light.turn_off"], True),
        (["light.*"], ["switch.turn_on"], False),
        (["light.turn_on"], ["light.turn_on"], True),
        (["script.turn_on"], ["script.turn_on"], True),
        (["script.turn_on"], ["script.turn_off"], False),
    ],
)
def test_the_services_list_of_a_sub_agent_is_inside_the_parents(
    parent_services: list[str], child_services: list[str], ok: bool
) -> None:
    parent = _defn(
        name="P",
        tools__ha={**CONTROL_HALL, "services": parent_services},
        guardrails__sub_agent_depth=1,
        budget__daily_usd=1.0,
    )
    child = _child(parent, tools__ha={**CONTROL_HALL, "services": child_services})
    assert (bound_errors(child, parent) == []) is ok


def test_a_wider_wake_up_and_workspace_inside_the_parent_pass() -> None:
    parent = _defn(
        name="P",
        guardrails__sub_agent_depth=1,
        budget__daily_usd=1.0,
        wake_up__min_interval_seconds=3600,
        workspace__quota_mb=100,
    )
    child = _child(parent, wake_up__min_interval_seconds=7200, workspace__quota_mb=50)
    assert bound_errors(child, parent) == []
    child = _child(parent, wake_up__min_interval_seconds=600)
    assert [e["loc"] for e in bound_errors(child, parent)] == [
        ["wake_up", "min_interval_seconds"]
    ]


def test_an_agent_that_can_have_sub_agents_needs_a_daily_budget() -> None:
    with pytest.raises(ValidationError, match="needs its own daily budget"):
        _defn(name="P", guardrails__sub_agent_depth=1)


def test_an_empty_limit_takes_the_value_of_the_parent() -> None:
    """Task-52: max_model_calls null means no cap; a sub-agent never gets
    it from a patch that removes the key."""
    data = merge_core(
        child_definition_data(PARENT, None),
        {"guardrails": {"max_model_calls": None}, "budget": {"daily_usd": None}},
    )
    data["name"] = "Child"
    assert "max_model_calls" not in data["guardrails"]
    child = AgentDefinition.model_validate(
        inherit_limits(data, PARENT), strict=False, by_alias=True
    )
    assert child.guardrails.max_model_calls == 4
    assert child.budget.daily_usd == 1.0
    assert bound_errors(child, PARENT) == []
    # A parent with no cap leaves the child free to have none.
    free = _defn(name="Free", guardrails__sub_agent_depth=1, budget__daily_usd=1.0)
    assert free.guardrails.max_model_calls is None
    assert bound_errors(_child(free), free) == []


def test_a_parent_with_depth_zero_has_no_sub_agents() -> None:
    parent = _defn(name="Flat")
    child = _child(parent)
    [error] = bound_errors(child, parent)
    assert error["loc"] == ["guardrails", "sub_agent_depth"]
    assert "depth 0" in error["msg"]


def test_the_depth_shrinks_with_the_distance() -> None:
    grandchild = _child(PARENT, guardrails__sub_agent_depth=1)
    # One level below the parent: depth 2 - 1 = 1 is the most.
    assert bound_errors(grandchild, PARENT, distance=1) == []
    # Two levels below: depth 2 - 2 = 0 is the most.
    errors = bound_errors(grandchild, PARENT, distance=2)
    assert [e["loc"] for e in errors] == [["guardrails", "sub_agent_depth"]]


# ------------------------------------------------------------ store


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = await Database.open(tmp_path / "hagent.db")
    try:
        yield database
    finally:
        await database.close()


async def _tree(db: Database) -> tuple[AgentService, Any, Any]:
    service = AgentService(db, ChangeEvents())
    parent = await service.create(PARENT)
    assert parent.private_store is not None
    data = child_definition_data(parent.definition, parent.private_store.id)
    data["name"] = "Child"
    child = await service.create(
        AgentDefinition.model_validate(data, strict=False, by_alias=True),
        parent_agent_id=parent.id,
    )
    return service, parent, child


async def test_every_write_path_checks_the_bounds(db: Database) -> None:
    service, parent, child = await _tree(db)
    assert child.parent_agent_id == parent.id
    wide = child.definition.model_copy(
        update={"tools": child.definition.tools.model_copy(update={"sandbox": True})}
    )
    # Create, edit (the management API and the manage tools), copy.
    with pytest.raises(DefinitionInvalidError) as info:
        await service.create(
            wide.model_copy(update={"name": "C2"}), parent_agent_id=parent.id
        )
    assert info.value.details[0]["type"] == "exceeds_parent"
    with pytest.raises(DefinitionInvalidError):
        await service.update(child.id, wide)
    # A draft test runs the same check.
    with pytest.raises(DefinitionInvalidError):
        await service.reader.check_draft(child.id, wide)
    copied = await service.copy(child.id)
    assert copied.parent_agent_id == parent.id
    # Restore and reset save through the same check: narrow the parent, then
    # restore a child version that the parent no longer allows.
    narrow = parent.definition.model_copy(
        update={
            "guardrails": parent.definition.guardrails.model_copy(update={"models": ()})
        }
    )
    allowlisted = child.definition.model_copy(
        update={"name": "Child", "instructions": "Other."}
    )
    child = await service.update(child.id, allowlisted)
    await service.update(parent.id, narrow)
    with pytest.raises(DefinitionInvalidError):
        await service.restore(child.id, 1)
    # The private store of the child is its own, not the parent's.
    assert child.private_store is not None
    assert child.private_store.id != parent.private_store.id


async def test_a_parent_delete_takes_its_sub_agents(db: Database) -> None:
    events = ChangeEvents()
    seen: list[tuple[str, str]] = []
    events.subscribe(lambda e: seen.append((e.action, e.id)))
    service, parent, child = await _tree(db)
    service._events = events
    await service.delete(parent.id, "delete")
    assert await service.reader.get(child.id) is None
    assert ("deleted", child.id) in seen
    assert ("deleted", parent.id) in seen


async def test_a_delete_returns_the_whole_subtree(db: Database) -> None:
    service, _parent, child = await _tree(db)
    data = child_definition_data(child.definition, child.private_store.id)
    data["name"] = "Grandchild"
    grandchild = await service.create(
        AgentDefinition.model_validate(data, strict=False, by_alias=True),
        parent_agent_id=child.id,
    )
    assert await service.delete(child.id, "keep") == [child.id, grandchild.id]


async def test_the_store_limits_the_sub_agents_of_a_parent(db: Database) -> None:
    service, parent, child = await _tree(db)
    for n in range(MAX_SUB_AGENTS - 1):
        await service.copy(child.id, name=f"Copy {n}")
    # The limit holds in the write transaction, also for a copy.
    with pytest.raises(SubAgentLimitError):
        await service.copy(child.id, name="One more")
    with pytest.raises(SubAgentLimitError):
        await service.create(
            child.definition.model_copy(update={"name": "Other"}),
            parent_agent_id=parent.id,
        )
    assert len(await service.reader.sub_agents(parent.id)) == MAX_SUB_AGENTS


async def test_the_reader_lists_the_tree(db: Database) -> None:
    _service, parent, child = await _tree(db)
    reader = AgentReader(db)
    assert [a.id for a in await reader.sub_agents(parent.id)] == [child.id]
    assert [a.id for a in await reader.ancestors(child.id)] == [parent.id]
    assert await reader.ancestors(parent.id) == []


# ------------------------------------------------------------ guards


def _admit(guard: InvocationGuard, ref: dict[str, str] = STRONG) -> None:
    guard.admit(
        ref["provider"],
        ref["model"],
        price_provider="openai",
        estimate=ESTIMATE,
        prices=PRICES,
    )


def test_a_sub_agent_call_must_pass_the_guard_of_the_parent() -> None:
    parent = InvocationGuard("p", PARENT)
    # The child allows gpt-strong with no price limit of its own.
    child_core = _defn(name="Child", guardrails__models=[STRONG])
    child = InvocationGuard("c", child_core, parent=parent)
    _admit(child)
    assert (child.model_calls, parent.model_calls) == (1, 1)
    # The parent limits gpt-strong to USD 6 per million input tokens; a
    # stricter parent limit refuses the call, and nothing counts.
    strict = PARENT.model_copy(
        update={
            "guardrails": PARENT.guardrails.model_copy(
                update={
                    "models": (
                        PARENT.guardrails.models[0].model_copy(
                            update={"max_input_usd_per_mtok": 1}
                        ),
                    )
                }
            )
        }
    )
    child = InvocationGuard("c", child_core, parent=InvocationGuard("p", strict))
    with pytest.raises(GuardrailError) as info:
        _admit(child)
    assert info.value.code == "price_limit"
    assert child.model_calls == 0
    # A model that the parent does not allow.
    other = {"provider": "openai", "model": "gpt-other"}
    child = InvocationGuard(
        "c", _defn(name="C", guardrails__models=[other]), parent=parent
    )
    with pytest.raises(GuardrailError) as info:
        _admit(child, other)
    assert info.value.code == "model_not_allowed"
    assert "parent" in info.value.message


def test_the_calls_of_a_sub_agent_count_toward_the_parent() -> None:
    parent = InvocationGuard("p", PARENT, model_calls=4)
    child = InvocationGuard(
        "c", _defn(name="C", guardrails__models=[STRONG]), parent=parent
    )
    with pytest.raises(GuardrailError) as info:
        _admit(child)
    assert info.value.code == "model_call_limit"
    assert child.model_calls == 0
    # A check-only copy (the fallback turn of a sub-agent) counts nothing.
    checks = child.checks_only()
    _admit(checks)
    assert parent.model_calls == 4


def test_a_message_counts_toward_the_call_limit_of_the_sender() -> None:
    parent = InvocationGuard("p", PARENT, model_calls=3)
    child = InvocationGuard("c", _defn(name="C"), parent=parent)
    child.count_message()
    assert parent.model_calls == 4
    with pytest.raises(GuardrailError) as info:
        child.count_message()
    assert info.value.code == "model_call_limit"
    # A sender with no cap (task-52 default) counts with no limit.
    free = InvocationGuard("f", _defn(name="F"))
    for _ in range(300):
        free.count_message()


def test_the_chain_depth_carries_across_sub_agents() -> None:
    parent = InvocationGuard("p", _defn(name="P", guardrails__max_chain_depth=3))
    child = InvocationGuard(
        "c", _defn(name="C", guardrails__max_chain_depth=10), parent=parent
    )
    parent.note_handler()  # the sub-agent handler of the parent
    child.note_handler()
    assert child.chain_room() == (1, 1)
    child.note_handler()
    assert child.chain_room() == (0, 1)
    assert parent.handlers_run == 3


async def test_an_invocation_task_drops_the_guard_of_its_creator() -> None:
    seen: list[InvocationGuard | None] = []

    async def job() -> None:
        # What the router does first in each invocation task.
        clear_context()
        seen.append(current_guard.get())

    async def leaky() -> None:
        seen.append(current_guard.get())

    with guarded("p", PARENT) as guard:
        clean = asyncio.create_task(job())
        leak = asyncio.create_task(leaky())
    await asyncio.gather(clean, leak)
    # Without the clear, a task keeps the guard after the block ended.
    assert seen == [None, guard]


# ------------------------------------------------------------ budgets


def _spec(agent_id: str) -> CallSpec:
    return CallSpec(agent_id, "openai", "chat", "gpt-4o-mini", "openai")


MILLION_INPUT = TokenUsage(input_tokens=1_000_000)


async def _agents(env: ProvidersEnv, rows: list[tuple[str, str | None]]) -> None:
    def run(conn: sqlite3.Connection) -> None:
        for agent_id, parent in rows:
            conn.execute(
                "INSERT INTO agents (id, name, enabled, current_version, created_at,"
                " updated_at, parent_agent_id) VALUES (?, ?, 1, 1, 'x', 'x', ?)",
                (agent_id, agent_id, parent),
            )

    await env.db.run(run)


async def test_the_spend_of_a_sub_agent_counts_toward_its_ancestors(
    providers_env: StartEnv,
) -> None:
    env = await providers_env(agent_daily_budget_usd=10.0)
    await _agents(env, [("top", None), ("mid", "top"), ("low", "mid")])
    meter = env.component.meter
    # gpt-4o-mini input costs USD 0.15 per million tokens.
    meter.set_agent_budgets({"top": 0.40, "mid": 5.0, "low": 5.0})

    async def spend(agent_id: str) -> None:
        async with meter.call(_spec(agent_id), MILLION_INPUT) as call:
            call.complete(MILLION_INPUT)

    await spend("low")
    await spend("mid")
    # The top agent has USD 0.10 left: the grandchild cannot spend 0.15.
    with pytest.raises(BudgetExceededError) as info:
        await spend("low")
    assert info.value.scope == "agent"
    assert "parent agent top" in str(info.value)
    state = await meter.budget_state("top")
    assert state.spent_usd == Decimal("0.30")
    # The sub-agent totals hold only its own subtree.
    assert (await meter.budget_state("low")).spent_usd == Decimal("0.15")
    assert (await meter.budget_state("mid")).spent_usd == Decimal("0.30")
