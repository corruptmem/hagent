"""Tests of the agent-owned runtime settings (TASK-82.2).

A code agent sets its chat model, cache lifetime, concurrency, on-failure
result, scheduling limits and tool-result threshold in the ``[runtime]``
table of ``agent.toml``. The app checks each field apart at each reload
point. A field that is not valid keeps its last valid value and starts an
error turn that names the field. The rest of the file applies.

The sync tests reuse the real scheduler and outputs of
``test_code_declarations``. No test needs a live HA instance or a provider.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents import runtime as ceilings
from hagent_app.agents.api import _summary_json, agent_json
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.runtime import FIELDS, AgentRuntime
from hagent_app.code.agent_toml import Declarations, Message, parse
from hagent_app.code.declarations import (
    APPLIED,
    RUNTIME_INVALID,
    RUNTIME_VALID,
    DeclarationSync,
)
from hagent_app.code.message_model import with_chat_model
from hagent_app.repos.runtime_rewrite import add_runtime
from hagent_app.router.component import fallback_result
from hagent_app.router.models import InvocationRequest, InvocationResult
from helpers.code import Rig
from helpers.wait import WAIT_SECONDS
from test_code_declarations import Sync, home, s  # noqa: F401 - fixtures
from test_code_wakes import Env, rig_env  # noqa: F401 - fixtures

RUNTIME = """
entry = "agent:handle"

[runtime.models]
chat = { provider = "anthropic", model = "claude-sonnet-5-5", reasoning_effort = "low" }
cache_lifetime = "1h"

[runtime.concurrency]
mode = "single"
queue_size = 3
coalesce = false

[runtime.on_failure]
mode = "fixed"
value = 21.5

[runtime.scheduling]
min_interval_seconds = 30
max_schedules = 5
debounce_seconds = 2

[runtime.tool_results]
threshold_chars = 12000
"""


def _parsed(text: str) -> Declarations:
    found = parse(text.encode())
    assert isinstance(found, Declarations), found
    return found


# ---------------------------------------------------------------- the parser


def test_each_runtime_field_is_read_from_the_file() -> None:
    decl = _parsed(RUNTIME)
    assert decl.runtime == {
        "models.chat": {
            "provider": "anthropic",
            "model": "claude-sonnet-5-5",
            "reasoning_effort": "low",
        },
        "models.cache_lifetime": "1h",
        "concurrency.mode": "single",
        "concurrency.queue_size": 3,
        "concurrency.coalesce": False,
        "on_failure": {"mode": "fixed", "value": 21.5},
        "scheduling.min_interval_seconds": 30,
        "scheduling.max_schedules": 5,
        "scheduling.debounce_seconds": 2.0,
        "tool_results.threshold_chars": 12000,
    }
    assert decl.runtime_errors == ()
    # The stored form holds the runtime, and reads back the same.
    again = Declarations.from_data(decl.sha256, decl.to_data())
    assert again.runtime == decl.runtime


def test_a_bad_field_never_makes_the_file_invalid() -> None:
    """AC2: a field that is not valid gives a message that names it. The
    other fields and the rest of the file stay valid."""
    text = RUNTIME.replace("queue_size = 3", "queue_size = 0").replace(
        'mode = "fixed"\nvalue = 21.5', 'mode = "fixed"'
    )
    text += "\n[runtime.models.extra]\nx = 1\n[runtime.wake]\nx = 1\n"
    decl = _parsed(text)
    assert "concurrency.queue_size" not in decl.runtime
    assert "on_failure" not in decl.runtime
    assert decl.runtime["concurrency.mode"] == "single"
    locs = [m.loc for m in decl.runtime_errors]
    assert locs == [
        "runtime.models.extra",
        "runtime.concurrency.queue_size",
        "runtime.on_failure",
        "runtime.wake",
    ]
    assert decl.entry == "agent:handle"


def test_a_runtime_table_that_is_not_a_table_gives_one_message() -> None:
    decl = _parsed("runtime = 3\n")
    assert decl.runtime == {}
    assert decl.runtime_errors == (Message("runtime", "takes a table"),)


def test_the_overlay_gives_the_agent_values_and_keeps_the_rest() -> None:
    definition = AgentDefinition.from_json(
        json.dumps(
            {
                "name": "Coder",
                "kind": "code",
                "instructions": "x",
                "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
            }
        )
    )
    runtime = AgentRuntime(_parsed(RUNTIME).runtime)
    effective = runtime.apply(definition)
    assert effective.models.chat.model == "claude-sonnet-5-5"
    assert effective.models.cache_lifetime == "1h"
    assert effective.concurrency.mode == "single"
    assert effective.concurrency.queue_size == 3
    # A field that the agent does not set keeps the definition value.
    assert effective.concurrency.coalesce_max_changes == 100
    assert effective.on_failure.value == 21.5
    assert effective.scheduling.max_schedules == 5
    assert effective.tool_results.threshold_chars == 12000
    assert AgentRuntime().apply(definition) is definition


def test_a_stored_value_that_no_longer_passes_is_left_out() -> None:
    runtime = AgentRuntime.from_data(
        {"concurrency.queue_size": 0, "concurrency.mode": "single", "other": 1}
    )
    assert runtime.values == {"concurrency.mode": "single"}
    assert AgentRuntime.from_data(None).values == {}
    assert set(runtime.to_data()) <= set(FIELDS)


# ------------------------------------------------------------------ the sync


async def test_the_runtime_applies_and_the_agent_reads_it(s: Sync) -> None:  # noqa: F811
    """AC1: the file sets the runtime. After the apply, the agent of the
    store reads the values of the file, with no operator change."""
    agent = await s.agent()
    lines = await s.apply(agent, RUNTIME)
    assert "- setting set: runtime.concurrency.queue_size (3)" in lines
    current = await s.env.agents.get(agent.id)
    assert current.runtime is not None
    assert current.effective.concurrency.queue_size == 3
    assert current.effective.models.chat.model == "claude-sonnet-5-5"
    # The operator definition is the same.
    assert current.definition == agent.definition
    # A change of one field gives one change line.
    lines = await s.apply(agent, RUNTIME.replace("queue_size = 3", "queue_size = 4"))
    assert lines == ["- setting changed: runtime.concurrency.queue_size (4)"]
    # A removed field gives the definition value again.
    lines = await s.apply(agent, RUNTIME.replace("queue_size = 3\n", ""))
    assert lines == ["- setting removed: runtime.concurrency.queue_size"]
    current = await s.env.agents.get(agent.id)
    assert current.effective.concurrency.queue_size == 10
    applied = await s.events(agent, APPLIED)
    assert applied[-1]["detail"]["items"] == [
        {"op": "removed", "kind": "setting", "name": "runtime.concurrency.queue_size"}
    ]


async def test_the_agent_api_shows_the_runtime(s: Sync) -> None:  # noqa: F811
    """The agent object holds the runtime values of the agent and the value
    of each field that the app uses. A list leaves them out."""
    agent = await s.agent()
    data = agent_json(await s.env.agents.get(agent.id))
    # An agent with no applied agent.toml has an empty runtime.
    assert data["runtime"]["values"] == {}
    assert set(data["runtime"]["effective"]) == set(FIELDS)
    await s.apply(agent, RUNTIME)
    current = await s.env.agents.get(agent.id)
    data = agent_json(current)
    assert data["runtime"]["values"]["concurrency.queue_size"] == 3
    effective = data["runtime"]["effective"]
    assert effective["concurrency.queue_size"] == 3
    assert effective["concurrency.coalesce_max_changes"] == 100
    assert effective["models.chat"]["model"] == "claude-sonnet-5-5"
    assert effective["on_failure"] == {"mode": "fixed", "value": 21.5}
    json.dumps(data)
    assert "runtime" not in _summary_json(current)
    pipeline = await s.env.agent(kind="pipeline")
    assert agent_json(await s.env.agents.get(pipeline.id))["runtime"] is None


async def test_a_bad_field_keeps_its_last_valid_value(s: Sync) -> None:  # noqa: F811
    """AC2: a field that is not valid keeps the last valid value of that
    field. The other fields of the file apply. The event names the field,
    once for each file."""
    agent = await s.agent()
    await s.apply(agent, RUNTIME)
    bad = RUNTIME.replace("queue_size = 3", "queue_size = 0").replace(
        'mode = "single"', 'mode = "restart"'
    )
    plan, tree = await s.prepare(agent, bad)
    assert plan.declarations is not None
    assert plan.declarations.runtime["concurrency.queue_size"] == 3
    assert plan.declarations.runtime["concurrency.mode"] == "restart"
    assert [m.loc for m in plan.declarations.runtime_errors] == [
        "runtime.concurrency.queue_size"
    ]
    current = await s.env.agents.get(agent.id)
    assert await s.sync.record_runtime(current, plan, tree)
    assert not await s.sync.record_runtime(current, plan, tree)
    [event] = await s.events(agent, RUNTIME_INVALID)
    assert event["detail"]["errors"][0]["loc"] == "runtime.concurrency.queue_size"
    await s.sync.apply(current, plan.declarations, tree)
    current = await s.env.agents.get(agent.id)
    assert current.effective.concurrency.queue_size == 3
    assert current.effective.concurrency.mode == "restart"


async def test_a_field_that_breaks_again_after_a_fix_starts_a_new_error_turn(
    s: Sync,  # noqa: F811
) -> None:
    """S1: break, apply, reload, fix, break with the same file. The second
    break records a new event (a new error turn). A reload of the same bad
    file after its apply records none."""
    agent = await s.agent()
    await s.apply(agent, RUNTIME)
    bad = RUNTIME.replace("queue_size = 3", "queue_size = 0")
    plan, tree = await s.prepare(agent, bad)
    assert plan.declarations is not None
    current = await s.env.agents.get(agent.id)
    assert await s.sync.record_runtime(current, plan, tree)
    await s.sync.apply(current, plan.declarations, tree)
    # A reload of the same bad file after its apply (for example at the
    # end of the error turn) starts no new error turn.
    plan, tree = await s.prepare(agent, bad)
    current = await s.env.agents.get(agent.id)
    assert not await s.sync.record_runtime(current, plan, tree)
    # The agent fixes the field.
    fixed, tree = await s.prepare(agent, RUNTIME)
    assert fixed.declarations is not None
    assert not fixed.declarations.runtime_errors
    assert not await s.sync.record_runtime(current, fixed, tree)
    assert not await s.sync.record_runtime(current, fixed, tree)
    await s.sync.apply(current, fixed.declarations, tree)
    [valid] = await s.events(agent, RUNTIME_VALID)
    assert valid["detail"]["sha256"] == fixed.declarations.sha256
    # The agent restores the bad file: the same hash and the same errors.
    plan, tree = await s.prepare(agent, bad)
    current = await s.env.agents.get(agent.id)
    assert await s.sync.record_runtime(current, plan, tree)
    assert not await s.sync.record_runtime(current, plan, tree)
    assert len(await s.events(agent, RUNTIME_INVALID)) == 2
    assert len(await s.events(agent, RUNTIME_VALID)) == 1


async def test_a_bad_field_with_no_last_value_takes_the_definition_value(
    s: Sync,  # noqa: F811
) -> None:
    agent = await s.agent()
    plan, _ = await s.prepare(
        agent, RUNTIME.replace("queue_size = 3", "queue_size = 0")
    )
    assert plan.declarations is not None
    assert "concurrency.queue_size" not in plan.declarations.runtime


@pytest.mark.parametrize(
    ("line", "field"),
    [
        ('mode = "single"', ("concurrency.mode", 'mode = "parallel"')),
        ("min_interval_seconds = 30", ("scheduling.min_interval_seconds", None)),
        ("max_schedules = 5", ("scheduling.max_schedules", None)),
        ("threshold_chars = 12000", ("tool_results.threshold_chars", None)),
    ],
)
async def test_the_fixed_ceilings_and_the_features_of_the_harness_hold(
    s: Sync,  # noqa: F811
    line: str,
    field: tuple[str, str | None],
) -> None:
    """A value past a fixed ceiling of the app, or one that needs a
    feature that the code harness does not have, is refused."""
    name, new = field
    past = {
        "scheduling.min_interval_seconds": (
            f"min_interval_seconds = {ceilings.MIN_INTERVAL_FLOOR_SECONDS - 1}"
        ),
        "scheduling.max_schedules": (
            f"max_schedules = {ceilings.MAX_SCHEDULES_CEILING + 1}"
        ),
        "tool_results.threshold_chars": (
            f"threshold_chars = {ceilings.TOOL_RESULT_CHARS_CEILING + 1}"
        ),
    }
    agent = await s.agent()
    plan, _ = await s.prepare(agent, RUNTIME.replace(line, new or past[name]))
    assert plan.declarations is not None
    assert name not in plan.declarations.runtime
    assert [m.loc for m in plan.declarations.runtime_errors] == [f"runtime.{name}"]


async def test_the_model_checks_of_the_operator_save_hold(s: Sync) -> None:  # noqa: F811
    """The checks of a definition save (the allowed and known models, the
    cache lifetime table) check the runtime models too."""

    def check(definition: AgentDefinition) -> list[dict[str, Any]]:
        if definition.models.chat.model == "claude-sonnet-5-5":
            return [
                {"loc": ["models", "chat"], "msg": "not allowed", "type": "x"},
                {"loc": ["budget"], "msg": "other", "type": "y"},
            ]
        return []

    sync = DeclarationSync(
        s.db,
        scheduler=lambda: s.env.scheduler,
        outputs=lambda: s.outputs,
        tool_names=lambda a: frozenset(
            t.name for t in s.env.tools.executor().tools_for(a.definition)
        ),
        definition_check=lambda: check,
    )
    agent = await s.env.agents.get((await s.agent()).id)
    plan = await sync.prepare(agent, s.run_tree(RUNTIME))
    assert plan.declarations is not None
    assert "models.chat" not in plan.declarations.runtime
    assert plan.declarations.runtime_errors == (
        Message("runtime.models.chat", "not allowed"),
    )


async def test_the_trigger_checks_use_the_scheduling_of_the_file(
    s: Sync,  # noqa: F811
) -> None:
    """The count and the interval of the triggers are checked against the
    scheduling of the file under check, not of the definition."""
    agent = await s.agent()
    many = RUNTIME.replace("max_schedules = 5", "max_schedules = 1") + (
        '\n[[triggers]]\nid = "a"\ntype = "time"\nevery_seconds = 300\n'
        '\n[[triggers]]\nid = "b"\ntype = "time"\nevery_seconds = 300\n'
    )
    plan, _ = await s.prepare(agent, many)
    assert plan.invalid is not None
    assert "scheduling.max_schedules" in plan.invalid.messages[0].msg
    fast = RUNTIME.replace(
        "min_interval_seconds = 30", "min_interval_seconds = 600"
    ) + ('\n[[triggers]]\nid = "a"\ntype = "time"\nevery_seconds = 300\n')
    plan, _ = await s.prepare(agent, fast)
    assert plan.invalid is not None
    assert plan.invalid.messages[0].loc == "triggers.a"


async def test_a_file_that_raises_a_limit_and_adds_triggers_applies(
    s: Sync,  # noqa: F811
) -> None:
    """The apply creates and changes the triggers under the scheduling
    limits of the file, not of the stored runtime. One change can raise
    max_schedules and add triggers, or lower the interval and use it."""
    agent = await s.agent()
    await s.apply(agent, RUNTIME)
    triggers = "".join(
        f'\n[[triggers]]\nid = "t{i}"\ntype = "time"\nevery_seconds = 20\n'
        for i in range(7)
    )
    text = (
        RUNTIME.replace("max_schedules = 5", "max_schedules = 8").replace(
            "min_interval_seconds = 30", "min_interval_seconds = 15"
        )
        + triggers
    )
    lines = await s.apply(agent, text)
    assert len([x for x in lines if x.startswith("- trigger ")]) == 7, lines
    assert len(await s.items(agent)) == 7
    current = await s.env.agents.get(agent.id)
    assert current.effective.scheduling.max_schedules == 8


def _old_file() -> str:
    """A file before TASK-82.2, before the first repository sync: the old
    values are in [core], and the file has no [runtime] table. Under the
    defaults (20 triggers, 60 s) its triggers are not valid."""
    triggers = "".join(
        f'\n[[triggers]]\nid = "t{i}"\ntype = "time"\nevery_seconds = 30\n'
        for i in range(25)
    )
    return (
        'entry = "agent:handle"\n'
        '\n[core.concurrency]\nmode = "single"\nqueue_size = 4\n'
        '\n[core.on_failure]\nmode = "fixed"\nvalue = "3"\n'
        "\n[core.scheduling]\nmin_interval_seconds = 30\nmax_schedules = 30\n"
        + triggers
    )


async def test_a_reload_before_the_first_sync_uses_the_old_values(
    s: Sync,  # noqa: F811
) -> None:
    """S2: at the upgrade, a reload can run before the repository sync
    moves the old values into [runtime]. That reload uses the old values
    of [core], not the defaults. The reload after the sync reads the same
    values and changes no setting."""
    agent = await s.agent()
    old = _old_file()
    plan, tree = await s.prepare(agent, old)
    assert plan.invalid is None, plan.invalid
    assert plan.declarations is not None
    assert plan.declarations.runtime_errors == ()
    assert plan.declarations.runtime == {
        "concurrency.mode": "single",
        "concurrency.queue_size": 4,
        "on_failure": {"mode": "fixed", "value": 3},
        "scheduling.min_interval_seconds": 30,
        "scheduling.max_schedules": 30,
    }
    current = await s.env.agents.get(agent.id)
    assert not await s.sync.record_runtime(current, plan, tree)
    await s.sync.apply(current, plan.declarations, tree)
    current = await s.env.agents.get(agent.id)
    assert current.effective.concurrency.queue_size == 4
    assert current.effective.on_failure.mode == "fixed"
    assert current.effective.scheduling.max_schedules == 30
    assert len(await s.items(agent)) == 25
    # The sync moves the values; the next reload applies no change.
    moved = add_runtime(old.encode()).decode()
    assert moved != old
    after, tree = await s.prepare(agent, moved)
    assert after.declarations is not None
    assert after.declarations.runtime == plan.declarations.runtime
    lines = await s.sync.apply(current, after.declarations, tree)
    assert not [line for line in lines if "runtime" in line]
    assert await s.events(agent, RUNTIME_INVALID) == []


# ------------------------------------------------------------ the error turn


class _Scheduler:
    def tool_env(self) -> object:
        return object()

    async def agent_items(self, agent_id: str) -> list[Any]:
        return []


class _Outputs:
    async def specs(self, agent_id: str) -> dict[str, Any]:
        return {}

    async def device_specs(self, agent_id: str) -> dict[str, Any]:
        return {}


async def test_a_bad_field_starts_one_error_turn_that_names_it(
    rig_env: tuple[Rig, Env],  # noqa: F811
) -> None:
    """AC2: the error turn names the field and says that it keeps its last
    valid value. It has its own fingerprint."""
    rig, env = rig_env
    sync = DeclarationSync(
        rig.db,
        scheduler=_Scheduler,  # type: ignore[arg-type]
        outputs=_Outputs,  # type: ignore[arg-type]
        tool_names=lambda _agent: frozenset(),
    )
    rig.runtime.parts = type(rig.runtime.parts)(
        **{
            name: getattr(rig.runtime.parts, name)
            for name in rig.runtime.parts.__dataclass_fields__
        }
        | {"declarations": lambda: sync}
    )
    agent = await rig.add_agent()
    rig.handler(agent, "def handle(inv):\n    return {}\n")
    rig.write(agent, "agent.toml", "[runtime.concurrency]\nqueue_size = 500\n")
    assert (await rig.invoke(agent, "a")).ok
    last = await sync.last_valid(agent.id)
    assert last is not None
    assert "concurrency.queue_size" not in last.runtime
    [(_, wake, _)] = await env.turn()
    entry = wake.failures["agent_toml:runtime"]
    assert entry.source == "agent_toml"
    assert entry.case is not None
    assert "runtime.concurrency.queue_size" in entry.case
    assert "last valid value" in entry.case
    assert "agent_toml:invalid" not in wake.failures


# ------------------------------------------------------------- the readers


async def test_the_scheduler_reads_the_runtime_after_the_apply(
    s: Sync,  # noqa: F811
) -> None:
    """AC1: the apply publishes a runtime change, and the scheduler reads
    the agent again: the debounce floor of the file applies with no
    operator change and no reload."""
    sync = DeclarationSync(
        s.db,
        scheduler=lambda: s.env.scheduler,
        outputs=lambda: s.outputs,
        tool_names=lambda a: frozenset(
            t.name for t in s.env.tools.executor().tools_for(a.definition)
        ),
        events=s.env.scheduler._events,
    )
    agent = await s.env.agents.get((await s.agent()).id)
    text = RUNTIME + (
        '\n[[triggers]]\nid = "rooms"\ntype = "event"\n'
        'entities = ["sensor.lounge_temp"]\ndebounce_seconds = 0\n'
    )
    tree = s.run_tree(text)
    plan = await sync.prepare(agent, tree)
    assert plan.declarations is not None
    await sync.apply(agent, plan.declarations, tree)

    async def floor() -> float:
        [item] = await s.env.scheduler.list_public(agent.id, "trigger")
        return float(item["debounce_seconds"])

    async with asyncio.timeout(WAIT_SECONDS):
        while await floor() != 2.0:  # noqa: ASYNC110 - polls test state
            await asyncio.sleep(0.005)


def test_a_chat_model_choice_wins_over_the_runtime_chat_model() -> None:
    """A chat message that names a model runs with that model, also when
    the agent set its chat model in [runtime]."""
    agent = _agent_with(RUNTIME)
    assert agent.effective.models.chat.model == "claude-sonnet-5-5"
    chosen = with_chat_model(agent, {"provider": "openai", "model": "gpt-5"})
    assert chosen.effective.models.chat.model == "gpt-5"
    # The choice of the own model with no effort keeps the effort of the
    # agent.
    same = with_chat_model(
        agent, {"provider": "anthropic", "model": "claude-sonnet-5-5"}
    )
    assert same.effective.models.chat.reasoning_effort == "low"


async def test_the_on_failure_result_of_the_runtime_applies() -> None:
    """The router applies the on-failure result of the agent."""
    agent = _agent_with(RUNTIME)
    base = InvocationResult(invocation_id="i", agent_id=agent.id, status="ok")
    request = InvocationRequest(agent_id=agent.id, source="event")
    result = await fallback_result(
        # A fixed result reads no database.
        None,  # type: ignore[arg-type]
        base,
        request,
        agent.effective,
        "code_failed",
    )
    assert result.result == 21.5


def _agent_with(text: str) -> Agent:
    definition = AgentDefinition.from_json(
        json.dumps(
            {
                "name": "Coder",
                "kind": "code",
                "instructions": "x",
                "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
            }
        )
    )
    return Agent(
        id="a1",
        name="Coder",
        enabled=True,
        version=1,
        definition=definition,
        private_store=None,
        created_at="2026-12-09T00:00:00+00:00",
        updated_at="2026-12-09T00:00:00+00:00",
        runtime=AgentRuntime(_parsed(text).runtime),
    )
