"""Tests of the sync of agent.toml (task-66.6, design-code-first 6).

The tests run the real scheduler and the real tools component against
``FakeHA`` with the sample home (``test_scheduler.scheduler_env``), and the
real store of managed outputs. The sync tests call ``DeclarationSync``
with a run tree that holds only ``agent.toml``. The reload tests start real
workers (``helpers.code``) on the same database, so a reload reads the file
from a real run tree. No test needs a live HA instance or a provider.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from apscheduler.triggers.interval import IntervalTrigger
from hagent_app.agents import Agent
from hagent_app.code import records
from hagent_app.code.agent_toml import GOAL_NOTE, MAX_LOC_CHARS, Declarations
from hagent_app.code.declarations import (
    APPLIED,
    INVALID,
    MAX_ERROR_CHARS,
    SHADOWED,
    DeclarationSync,
    Plan,
)
from hagent_app.code.library import render
from hagent_app.code.runtree import RunTree
from hagent_app.http.events import ChangeEvent, ChangeEvents
from hagent_app.inputs import InputsComponent
from hagent_app.outputs import OutputsComponent
from hagent_app.scheduler import store as sched_store
from hagent_app.scheduler.component import trigger_block
from hagent_app.storage import Database
from helpers.code import Rig, make_rig
from helpers.fake_ha import FakeHA
from helpers.home import populate
from helpers.wait import wait_until
from test_scheduler import Env, scheduler_env

SCOPE = {"level": "read", "scope": {"entities": ["sensor.lounge_temp"]}}
FIRST = """
entry = "agent:handle"

[[triggers]]
id = "rooms"
type = "event"
entities = ["sensor.lounge_temp"]
debounce_seconds = 0

[[triggers]]
id = "tick"
type = "time"
every_seconds = 300
data = { purpose = "control step" }

[[triggers]]
id = "daily"
type = "time"
cron = "0 4 * * *"

[outputs.flow_target]
platform = "sensor"
name = "Flow target"
unit = "°C"
device_class = "temperature"
"""
SECOND = """
entry = "agent:handle"

[[triggers]]
id = "rooms"
type = "event"
entities = ["sensor.lounge_temp"]
debounce_seconds = 10

[[triggers]]
id = "tick"
type = "time"
every_seconds = 300
data = { purpose = "control step" }

[[triggers]]
id = "hourly"
type = "time"
cron = "0 * * * *"

[outputs.flow_target]
platform = "sensor"
name = "Flow target value"
unit = "°C"
device_class = "temperature"

[outputs.heating]
platform = "binary_sensor"
name = "Heating on"
"""


@dataclass
class Sync:
    env: Env
    outputs: OutputsComponent
    sync: DeclarationSync
    base: Path
    inputs: InputsComponent
    count: int = 0

    @property
    def db(self) -> Database:
        return self.env.ctx.db

    async def agent(self, **changes: Any) -> Agent:
        changes.setdefault("tools__ha", SCOPE)
        changes.setdefault("scheduling__debounce_seconds", 0)
        return await self.env.agent(kind="code", **changes)

    def run_tree(
        self, text: str | None, refused: tuple[tuple[str, str], ...] = ()
    ) -> RunTree:
        self.count += 1
        folder = self.base / f"r-{self.count}"
        (folder / "code").mkdir(parents=True)
        if text is not None:
            (folder / "code" / "agent.toml").write_text(text)
        return RunTree(folder.name, folder, "c0ffee", False, 1, refused)

    async def prepare(self, agent: Agent, text: str | None) -> tuple[Plan, RunTree]:
        current = await self.env.agents.get(agent.id)
        tree = self.run_tree(text)
        plan = await self.sync.prepare(current, tree)
        await self.sync.record(current, plan, tree)
        return plan, tree

    async def apply(self, agent: Agent, text: str) -> list[str]:
        plan, tree = await self.prepare(agent, text)
        assert plan.declarations is not None, plan.invalid
        current = await self.env.agents.get(agent.id)
        return await self.sync.apply(current, plan.declarations, tree)

    async def items(
        self, agent: Agent
    ) -> dict[tuple[str, str | None], sched_store.Item]:
        items = await self.db.run(
            lambda c: sched_store.list_items(c, agent_id=agent.id)
        )
        return {(i.kind, i.declared_id): i for i in items}

    async def output_specs(self, agent: Agent) -> dict[str, dict[str, Any]]:
        return {k: r.spec for k, r in (await self.outputs.specs(agent.id)).items()}

    async def events(
        self, agent: Agent, kind: str | None = None
    ) -> list[dict[str, Any]]:
        def select(conn: Any) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT kind, path, detail FROM code_repo_events WHERE agent_id = ? "
                "ORDER BY id",
                (agent.id,),
            ).fetchall()
            return [
                {"kind": r[0], "path": r[1], "detail": json.loads(r[2])} for r in rows
            ]

        found = await self.db.run(select)
        return [e for e in found if kind is None or e["kind"] == kind]


def _sync(
    env: Env, outputs: OutputsComponent, inputs: InputsComponent | None = None
) -> DeclarationSync:
    def tool_names(agent: Agent) -> frozenset[str]:
        return frozenset(
            t.name for t in env.tools.executor().tools_for(agent.definition)
        )

    return DeclarationSync(
        env.ctx.db,
        scheduler=lambda: env.scheduler,
        outputs=lambda: outputs,
        tool_names=tool_names,
        inputs=lambda: inputs,
    )


@pytest.fixture
def home(fake_ha: FakeHA) -> FakeHA:
    populate(fake_ha)
    return fake_ha


@pytest.fixture
async def s(home: FakeHA, tmp_path: Path) -> AsyncIterator[Sync]:
    (tmp_path / "env").mkdir()
    async with scheduler_env(home, tmp_path / "env") as env:
        env.agents._code_agents = lambda: True
        outputs = OutputsComponent()
        outputs.bind(env.ctx.db)
        env.scheduler.state_store.outputs = outputs
        inputs = InputsComponent(ChangeEvents())
        inputs.bind(env.ctx.db)
        yield Sync(env, outputs, _sync(env, outputs, inputs), tmp_path / "runs", inputs)


# ------------------------------------------------------------ AC 2: the sync


async def test_an_old_goal_table_applies_with_a_note(s: Sync) -> None:
    """AC5 (TASK-100): an old [goal] table is ignored. The file applies, and
    the applied event of the new file hash tells the agent with a note. The
    same file again adds no event."""
    agent = await s.agent()
    text = FIRST + '\n[goal]\ntext = "Tune the heat model"\ndone = true\n'
    lines = await s.apply(agent, text)
    assert not any("goal" in line for line in lines)
    applied = await s.events(agent, APPLIED)
    assert applied[-1]["detail"]["changes"][-1] == f"- {GOAL_NOTE}"
    assert applied[-1]["detail"]["notes"] == [GOAL_NOTE]
    await s.apply(agent, text)
    assert len(await s.events(agent, APPLIED)) == len(applied)


async def test_an_apply_with_only_notes_records_the_notes(s: Sync) -> None:
    """TASK-162: a new file hash with a note and no change records the note
    in `notes`. It has no item, so the chat shows it from `notes`."""
    agent = await s.agent()
    await s.apply(agent, FIRST)
    lines = await s.apply(agent, FIRST + '\n[goal]\ntext = "x"\n')
    assert lines == []
    detail = (await s.events(agent, APPLIED))[-1]["detail"]
    assert detail["items"] == []
    assert detail["notes"] == [GOAL_NOTE]
    assert detail["changes"] == [f"- {GOAL_NOTE}"]


async def test_a_valid_change_creates_changes_and_deletes_exactly_the_differences(
    s: Sync,
) -> None:
    agent = await s.agent()
    lines = await s.apply(agent, FIRST)
    assert lines == [
        "- trigger added: rooms (event state_changed sensor.lounge_temp)",
        "- trigger added: tick (every 300 s)",
        "- trigger added: daily (cron 0 4 * * *)",
        "- output added: flow_target (sensor 'Flow target')",
    ]
    first = await s.items(agent)
    assert set(first) == {
        ("trigger", "rooms"),
        ("trigger", "tick"),
        ("trigger", "daily"),
    }
    assert first["trigger", "tick"].spec == {
        "type": "time",
        "every_seconds": 300,
        "deliver": "code",
        "data": {"purpose": "control step"},
    }
    assert set(await s.output_specs(agent)) == {"flow_target"}

    lines = await s.apply(agent, SECOND)
    assert lines == [
        "- trigger removed: daily",
        "- trigger changed: rooms (event state_changed sensor.lounge_temp)",
        "- output changed: flow_target (sensor 'Flow target value')",
        "- trigger added: hourly (cron 0 * * * *)",
        "- output added: heating (binary_sensor 'Heating on')",
    ]
    second = await s.items(agent)
    assert set(second) == {
        ("trigger", "rooms"),
        ("trigger", "tick"),
        ("trigger", "hourly"),
    }
    # An unchanged item keeps its row; a changed item keeps its ID.
    assert second["trigger", "tick"] == first["trigger", "tick"]
    assert second["trigger", "rooms"].id == first["trigger", "rooms"].id
    assert second["trigger", "rooms"].spec["debounce_seconds"] == 10.0
    outputs = await s.output_specs(agent)
    assert outputs["flow_target"]["name"] == "Flow target value"
    assert outputs["heating"]["platform"] == "binary_sensor"

    applied = await s.events(agent, APPLIED)
    assert [e["detail"]["changes"] for e in applied] == [
        [
            "- trigger added: rooms (event state_changed sensor.lounge_temp)",
            "- trigger added: tick (every 300 s)",
            "- trigger added: daily (cron 0 4 * * *)",
            "- output added: flow_target (sensor 'Flow target')",
        ],
        lines,
    ]
    assert applied[-1]["path"] == "agent.toml"
    assert applied[-1]["detail"]["commit"] == "c0ffee"
    last = await s.sync.last_valid(agent.id)
    assert last is not None
    assert set(last.triggers) == {"rooms", "tick", "hourly"}


async def test_each_change_line_has_an_item_with_fields(s: Sync) -> None:
    """TASK-162: the event holds each change as an item for the chat, in
    the order of the lines. The lines stay as they were."""
    agent = await s.agent()
    await s.apply(agent, FIRST)
    lines = await s.apply(agent, SECOND)
    applied = await s.events(agent, APPLIED)
    first, second = (e["detail"] for e in applied)
    assert first["items"] == [
        {
            "op": "added",
            "kind": "trigger",
            "name": "rooms",
            "trigger_type": "event",
            "detail": "state changes of 1 entities",
            "entity_ids": ["sensor.lounge_temp"],
        },
        {
            "op": "added",
            "kind": "trigger",
            "name": "tick",
            "trigger_type": "time",
            "detail": "every 300 s",
        },
        {
            "op": "added",
            "kind": "trigger",
            "name": "daily",
            "trigger_type": "time",
            "detail": "cron 0 4 * * *",
        },
        {
            "op": "added",
            "kind": "output",
            "name": "flow_target",
            "detail": "sensor 'Flow target'",
        },
    ]
    assert second["changes"] == lines
    assert [(i["op"], i["kind"], i["name"]) for i in second["items"]] == [
        ("removed", "trigger", "daily"),
        ("changed", "trigger", "rooms"),
        ("changed", "output", "flow_target"),
        ("added", "trigger", "hourly"),
        ("added", "output", "heating"),
    ]
    assert "detail" not in second["items"][0]


async def test_a_reload_with_no_change_writes_nothing(s: Sync) -> None:
    agent = await s.agent()
    await s.apply(agent, FIRST)
    items = await s.items(agent)
    outputs = await s.outputs.specs(agent.id)
    events = await s.events(agent)
    assert await s.apply(agent, FIRST) == []
    assert await s.items(agent) == items
    assert await s.outputs.specs(agent.id) == outputs
    assert await s.events(agent) == events


async def test_a_declared_schedule_and_subscription_reach_the_code_by_their_ids(
    s: Sync, home: FakeHA
) -> None:
    agent = await s.agent()
    await s.apply(agent, FIRST)
    items = await s.items(agent)
    tick = items["trigger", "tick"]
    job = s.env.job(f"item:{tick.id}")
    assert isinstance(job.trigger, IntervalTrigger)
    assert job.trigger.interval.total_seconds() == 300
    await s.env.scheduler.fire(f"item:{tick.id}")
    request = s.env.router.of("schedule")[0]
    schedule = request.data["schedule"]
    assert (schedule["id"], schedule["item_id"]) == ("tick", tick.id)
    assert schedule["type"] == "interval"
    assert schedule["every_seconds"] == 300
    trigger = request.data["trigger"]
    assert (trigger["id"], trigger["type"], trigger["deliver"]) == (
        "tick",
        "time",
        "code",
    )
    assert request.data["data"] == {"purpose": "control step"}

    await home.set_state("sensor.lounge_temp", "19.5")
    await wait_until(lambda: len(s.env.router.of("event")) == 1, 4.0)
    event = s.env.router.of("event")[0]
    rooms = items["trigger", "rooms"]
    assert event.data["subscription"] == {
        "id": "rooms",
        "item_id": rooms.id,
        "event_type": "state_changed",
    }
    assert event.data["changes"][0]["entity_id"] == "sensor.lounge_temp"


async def test_an_item_that_the_file_does_not_declare_is_removed(s: Sync) -> None:
    agent = await s.agent()
    await s.env.scheduler.create_item(
        agent.id, "trigger", {"type": "time", "cron": "0 3 * * *"}
    )
    lines = await s.apply(agent, "")
    assert len(lines) == 1
    assert lines[0].startswith("- trigger removed: ")
    assert await s.items(agent) == {}


# ------------------------------------------------------------ AC 3: invalid


async def test_an_invalid_file_changes_nothing_and_keeps_the_last_valid_version(
    s: Sync,
) -> None:
    agent = await s.agent()
    await s.apply(agent, FIRST)
    items = await s.items(agent)
    outputs = await s.outputs.specs(agent.id)
    last = await s.sync.last_valid(agent.id)
    bad = FIRST.replace('entry = "agent:handle"', 'entry = "other:run"\nextra = 1')
    plan, _ = await s.prepare(agent, bad)
    assert plan.declarations is None
    assert plan.invalid is not None
    # The worker starts with the entry function of the last valid version.
    assert (plan.entry, plan.invocation) == ("agent:handle", "dict")
    assert await s.items(agent) == items
    assert await s.outputs.specs(agent.id) == outputs
    assert await s.sync.last_valid(agent.id) == last
    found = await s.events(agent, INVALID)
    assert len(found) == 1
    detail = found[0]["detail"]
    assert detail["errors"] == [
        {"loc": "extra", "msg": "Extra inputs are not permitted"}
    ]
    assert detail["fingerprint"] == "agent_toml:invalid"
    assert detail["kept_sha256"] == last.sha256 if last else False
    assert detail["sha256"] is not None
    # The same file again records no second event; a new file does.
    await s.prepare(agent, bad)
    assert len(await s.events(agent, INVALID)) == 1
    await s.prepare(agent, bad + "\nmore = 2\n")
    assert len(await s.events(agent, INVALID)) == 2


async def test_a_refused_or_missing_file_is_invalid_and_names_the_reason_only(
    s: Sync,
) -> None:
    agent = await s.agent()
    await s.apply(agent, FIRST)
    items = await s.items(agent)
    tree = s.run_tree("entry = 'leak:handle'", refused=(("agent.toml", "symlink"),))
    plan = await s.sync.prepare(agent, tree)
    assert plan.invalid is not None
    assert [m.msg for m in plan.invalid.messages] == [
        "the app refused to read the file (symlink)"
    ]
    plan, _ = await s.prepare(agent, None)
    assert plan.invalid is not None
    assert [m.msg for m in plan.invalid.messages] == ["the file is missing"]
    # Neither is an empty file: nothing is deleted.
    assert await s.items(agent) == items


# ------------------------------------------------------------ AC 4: limits


async def _refused(s: Sync, agent: Agent, text: str) -> list[tuple[str, str]]:
    plan, _ = await s.prepare(agent, text)
    assert plan.declarations is None
    assert plan.invalid is not None
    assert await s.items(agent) == {}
    assert await s.output_specs(agent) == {}
    return [(m.loc, m.msg) for m in plan.invalid.messages]


@pytest.mark.parametrize(
    ("changes", "text", "loc", "part"),
    [
        ({"scheduling__max_schedules": 2},
         "[[triggers]]\nid='a'\ntype='time'\nevery_seconds=600\n"
         "[[triggers]]\nid='b'\ntype='time'\nevery_seconds=600\n"
         "[[triggers]]\nid='c'\ntype='event'\nentities=['sensor.lounge_temp']",
         "triggers", "at most 2 (scheduling.max_schedules)"),
        ({"scheduling__min_interval_seconds": 120},
         "[[triggers]]\nid='a'\ntype='time'\nevery_seconds=60", "triggers.a",
         "min_interval"),
        ({"scheduling__min_interval_seconds": 120},
         "[[triggers]]\nid='a'\ntype='time'\ncron='* * * * *'", "triggers.a",
         "min_interval"),
        # The minimum interval holds for a conversation trigger too.
        ({"scheduling__min_interval_seconds": 120},
         "[[triggers]]\nid='a'\ntype='time'\ncron='* * * * *'\n"
         "deliver='conversation'", "triggers.a", "min_interval"),
        # Scope: an out-of-scope event trigger is refused, so it never
        # reaches HA (no subscription).
        ({}, "[[triggers]]\nid='hall'\ntype='event'\nentities=['light.hall']",
         "triggers.hall", "out_of_scope"),
        ({}, "[[triggers]]\nid='e'\ntype='event'\nevent_type='door_opened'",
         "triggers.e", "event_not_permitted"),
        ({"tools__ha": {"level": "admin"}},
         "[[triggers]]\nid='e'\ntype='event'\nevent_type='call_service'",
         "triggers.e", "event_not_permitted"),
        # The old names are read as triggers, with the same checks.
        ({}, "[[subscriptions]]\nid='hall'\nentities=['light.hall']",
         "triggers.hall", "out_of_scope"),
        ({"guardrails__max_outputs": 1},
         "[outputs.a]\nplatform='sensor'\nname='A'\n"
         "[outputs.b]\nplatform='sensor'\nname='B'",
         "outputs", "at most 1 (guardrails.max_outputs)"),
        ({"guardrails__output_keys": ["flow_*"]},
         "[outputs.other]\nplatform='sensor'\nname='A'",
         "outputs.other", "guardrails.output_keys"),
        ({"guardrails__output_platforms": ["sensor"]},
         "[outputs.flow]\nplatform='binary_sensor'\nname='A'",
         "outputs.flow", "guardrails.output_platforms"),
        # TASK-83: the inputs count against max_outputs with the outputs,
        # and pass the outputs allowlist.
        ({"guardrails__max_outputs": 2},
         "[outputs.a]\nplatform='sensor'\nname='A'\n"
         "[inputs.b]\nplatform='button'\nname='B'\n"
         "[inputs.c]\nplatform='switch'\nname='C'",
         "inputs", "at most 2 together (guardrails.max_outputs)"),
        ({"guardrails__output_keys": ["flow_*"]},
         "[inputs.other]\nplatform='button'\nname='A'",
         "inputs.other", "guardrails.output_keys"),
        ({"guardrails__output_platforms": ["sensor", "select"]},
         "[inputs.flow]\nplatform='button'\nname='A'",
         "inputs.flow", "guardrails.output_platforms"),
        ({}, "[tools]\nllm_hidden=['ha.nothing']", "tools.llm_hidden",
         "not a tool of the core: ha.nothing"),
    ],
)  # fmt: skip
async def test_a_declaration_past_a_core_limit_is_refused(
    s: Sync, changes: dict[str, Any], text: str, loc: str, part: str
) -> None:
    agent = await s.agent(**changes)
    found = await _refused(s, agent, text)
    assert any(m_loc == loc and part in msg for m_loc, msg in found), found
    assert len(await s.events(agent, INVALID)) == 1


async def test_the_platform_of_an_output_stays_fixed(s: Sync) -> None:
    agent = await s.agent()
    await s.apply(agent, "[outputs.flow]\nplatform='sensor'\nname='A'")
    plan, _ = await s.prepare(
        agent, "[outputs.flow]\nplatform='binary_sensor'\nname='A'"
    )
    assert plan.invalid is not None
    assert [m.loc for m in plan.invalid.messages] == ["outputs.flow.platform"]
    assert (await s.output_specs(agent))["flow"]["platform"] == "sensor"


async def test_a_hidden_tool_inside_the_core_and_a_wake_trigger_are_kept(
    s: Sync,
) -> None:
    agent = await s.agent()
    await s.apply(
        agent,
        "[[triggers]]\nid='wake'\ntype='time'\ncron='0 5 * * *'\n"
        "deliver='conversation'\ninstructions='Check your code.'\n"
        "[tools]\nllm_hidden=['ha.get_history']\n"
        "[index]\nexclude=['workspace/raw/**']",
    )
    last = await s.sync.last_valid(agent.id)
    assert last is not None
    assert last.triggers["wake"]["deliver"] == "conversation"
    assert last.llm_hidden == ("ha.get_history",)
    assert last.index_exclude == ("workspace/raw/**",)
    # The wake trigger is a scheduler item like any other trigger. The sync
    # submits nothing.
    assert s.env.router.requests == []
    wake = (await s.items(agent))["trigger", "wake"]
    assert wake.spec["instructions"] == "Check your code."


@pytest.mark.parametrize("kind", ["schedule", "subscription"])
async def test_the_self_tools_refuse_an_old_kind_and_name_the_new_one(
    s: Sync, kind: str
) -> None:
    agent = await s.env.agent(tools__self=True)
    result = await s.env.call(
        agent,
        "self.create",
        {"kind": kind, "spec": {"type": "time", "every_seconds": 600}},
    )
    assert not result.ok
    assert result.error_code == "renamed"
    assert "trigger" in (result.error or "")


async def test_the_outputs_allowlist_also_holds_for_the_self_tools(s: Sync) -> None:
    agent = await s.env.agent(
        tools__self=True,
        guardrails__output_keys=["flow_*"],
        guardrails__output_platforms=["sensor"],
    )
    spec = {"key": "other", "name": "Other", "platform": "sensor"}
    result = await s.env.call(agent, "self.create", {"kind": "output", "spec": spec})
    assert not result.ok
    assert result.error_code == "not_allowed"
    spec = {"key": "flow_a", "name": "A", "platform": "binary_sensor"}
    result = await s.env.call(agent, "self.create", {"kind": "output", "spec": spec})
    assert result.error_code == "not_allowed"
    spec = {"key": "flow_a", "name": "A", "platform": "sensor"}
    result = await s.env.call(agent, "self.create", {"kind": "output", "spec": spec})
    assert result.ok, result.error


# ------------------------------------------------------------ reloads


@dataclass
class Both:
    s: Sync
    rig: Rig


@pytest.fixture
async def b(s: Sync, tmp_path: Path) -> AsyncIterator[Both]:
    (tmp_path / "rig").mkdir()
    rig = await make_rig(
        tmp_path / "rig",
        db=s.db,
        client=True,
        declarations=lambda: s.sync,
        inputs=s.inputs.values,
    )
    try:
        yield Both(s, rig)
    finally:
        await rig.close()


async def _code_agent(b: Both, name: str = "Coder") -> Agent:
    return await b.rig.add_agent(
        name=name, tools={"ha": SCOPE}, scheduling={"debounce_seconds": 0}
    )


def _schedule_request(item: sched_store.Item) -> dict[str, Any]:
    return {
        "schedule": {
            "id": item.declared_id,
            "item_id": item.id,
            "type": "interval",
            "due_at": "2026-11-28T00:00:00+00:00",
            "missed_count": 1,
            "every_seconds": 300,
        },
        "trigger": {
            "id": item.declared_id,
            "item_id": item.id,
            "type": "time",
            "deliver": "code",
            "instructions": "Step the control loop.",
            "every_seconds": 300,
            "data": {"purpose": "control step"},
            "due_at": "2026-11-28T00:00:00+00:00",
            "missed_count": 1,
        },
        "data": {"purpose": "control step"},
    }


async def test_a_reload_applies_the_file_and_the_typed_entry_function(b: Both) -> None:
    agent = await _code_agent(b)
    b.rig.write(
        agent,
        "src/control/main.py",
        "from hagent import Invocation\n"
        "def run(inv: Invocation):\n"
        "    return {'log': [type(inv).__name__, inv.schedule.id,"
        " inv.schedule_data, inv.trigger.id, inv.trigger.type,"
        " inv.instructions, inv.trigger.every_seconds, inv.trigger.data]}\n",
    )
    b.rig.write(
        agent,
        "agent.toml",
        'entry = "control.main:run"\ninvocation = "typed"\n'
        + FIRST.replace('entry = "agent:handle"', ""),
    )
    assert await b.rig.runtime.reload(agent.id, "test", start_if_idle=True) == (
        "reloaded"
    )
    items = await b.s.items(agent)
    assert set(items) == {
        ("trigger", "rooms"),
        ("trigger", "tick"),
        ("trigger", "daily"),
    }
    request = _schedule_request(items["trigger", "tick"])
    # The block is the one that the scheduler builds (the file gives the
    # trigger no instructions; the request adds them).
    due = datetime(2026, 11, 28, tzinfo=UTC)
    built = trigger_block(items["trigger", "tick"], due)
    assert built | {"instructions": "Step the control loop."} == request["trigger"]
    outcome = await b.rig.invoke(agent, source="schedule", data=request)
    assert outcome.ok, outcome.record
    assert outcome.record.log == [
        "ScheduleInvocation",
        "tick",
        {"purpose": "control step"},
        "tick",
        "time",
        "Step the control loop.",
        300,
        {"purpose": "control step"},
    ]


async def test_a_failed_import_keeps_the_old_declarations(b: Both) -> None:
    agent = await _code_agent(b)
    b.rig.handler(agent, "def handle(inv):\n    return {'log': 'old'}\n")
    b.rig.write(agent, "agent.toml", FIRST)
    assert await b.rig.runtime.reload(agent.id, "test", start_if_idle=True) == (
        "reloaded"
    )
    items = await b.s.items(agent)
    b.rig.handler(agent, "import missing_module\n")
    b.rig.write(agent, "agent.toml", SECOND)
    assert await b.rig.runtime.reload(agent.id, "test") == "failed"
    assert await b.s.items(agent) == items
    assert (await b.rig.invoke(agent, "b")).record.log == "old"


async def test_an_invalid_file_starts_the_worker_with_the_last_valid_entry(
    b: Both,
) -> None:
    agent = await _code_agent(b)
    b.rig.handler(
        agent,
        "def handle(inv):\n    return {'log': 'one'}\n"
        "def other(inv):\n    return {'log': 'two'}\n",
    )
    b.rig.write(agent, "agent.toml", 'entry = "agent:handle"\n')
    assert (await b.rig.invoke(agent, "a")).record.log == "one"
    b.rig.write(agent, "agent.toml", 'entry = "agent:other"\nwrong = true\n')
    assert await b.rig.runtime.reload(agent.id, "test") == "reloaded"
    assert (await b.rig.invoke(agent, "b")).record.log == "one"
    b.rig.write(agent, "agent.toml", 'entry = "agent:other"\n')
    assert await b.rig.runtime.reload(agent.id, "test") == "reloaded"
    assert (await b.rig.invoke(agent, "c")).record.log == "two"


async def test_a_tree_that_shadows_the_client_library_gets_a_warning(b: Both) -> None:
    agent = await _code_agent(b)
    b.rig.handler(agent, "def handle(inv):\n    return None\n")
    # The dict form: the typed form would import hagent.types of the tree.
    b.rig.write(agent, "agent.toml", 'entry = "agent:handle"\n')
    b.rig.write(agent, "src/hagent/__init__.py", "")
    assert (await b.rig.invoke(agent)).ok
    found = await b.s.events(agent, SHADOWED)
    assert [e["detail"]["paths"] for e in found] == [["src/hagent/"]]
    # The next reload with the same tree records no second event.
    assert await b.rig.runtime.reload(agent.id, "test") == "reloaded"
    assert len(await b.s.events(agent, SHADOWED)) == 1


DEEP_DATA = (
    "[[schedules]]\nid = 'tick'\ncron = '0 4 * * *'\ndata = "
    + "{a = " * 1000
    + "1"
    + "}" * 1000
    + "\n"
)


async def test_a_deep_file_on_reload_is_invalid_and_keeps_the_last_valid_entry(
    b: Both,
) -> None:
    agent = await _code_agent(b)
    b.rig.handler(agent, "def handle(inv):\n    return {'log': 'one'}\n")
    b.rig.write(agent, "agent.toml", 'entry = "agent:handle"\n')
    assert (await b.rig.invoke(agent, "a")).record.log == "one"
    b.rig.write(agent, "agent.toml", 'entry = "agent:other"\n' + DEEP_DATA)
    assert await b.rig.runtime.reload(agent.id, "test") == "reloaded"
    assert (await b.rig.invoke(agent, "b")).record.log == "one"
    found = await b.s.events(agent, INVALID)
    assert [e["detail"]["errors"][0]["msg"] for e in found] == [
        "the file nests arrays or tables deeper than 32 levels"
    ]


async def test_an_unexpected_error_of_the_check_gives_a_generic_message(
    b: Both, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await _code_agent(b)
    b.rig.handler(agent, "def handle(inv):\n    return {'log': 'one'}\n")
    b.rig.write(agent, "agent.toml", 'entry = "agent:handle"\n')

    async def broken(*_: Any) -> Plan:
        msg = "marker-77d1 inside the check"
        raise RuntimeError(msg)

    monkeypatch.setattr(b.s.sync, "prepare", broken)
    outcome = await b.rig.invoke(agent, "a")
    assert outcome.record.log == "one"
    found = await b.s.events(agent, INVALID)
    assert len(found) == 1
    text = json.dumps(found[0]["detail"])
    assert "internal error" in text
    assert "marker-77d1" not in text


def _seed_invocations(agents: list[Agent]) -> Any:
    def seed(conn: Any) -> None:
        for n, agent in enumerate(agents):
            records.insert(
                conn,
                records.CodeRecord(
                    invocation_id=f"old-{n}",
                    agent_id=agent.id,
                    kind="event",
                    mode="live",
                    started_at=f"2026-11-2{n}T00:00:00+00:00",
                    ended_at=f"2026-11-2{n}T00:00:01+00:00",
                    wall_ms=1.0,
                    status="ok",
                ),
            )

    return seed


async def test_a_deep_file_of_one_agent_does_not_stop_the_prestart_of_another(
    b: Both,
) -> None:
    first, second = await _code_agent(b, "One"), await _code_agent(b, "Two")
    for agent in (first, second):
        b.rig.handler(agent, "def handle(inv):\n    return None\n")
    # The second agent is the most recent, so its prestart runs first.
    b.rig.write(second, "agent.toml", DEEP_DATA)
    b.rig.write(first, "agent.toml", FIRST)
    await b.s.db.run(_seed_invocations([first, second]))
    assert await b.rig.runtime.prestart() == 2
    assert set(b.rig.runtime.live_workers()) == {first.id, second.id}
    assert ("trigger", "tick") in await b.s.items(first)
    assert len(await b.s.events(second, INVALID)) == 1


async def test_a_failed_reload_of_one_agent_does_not_stop_the_prestart(
    b: Both, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = await _code_agent(b, "One"), await _code_agent(b, "Two")
    for agent in (first, second):
        b.rig.handler(agent, "def handle(inv):\n    return None\n")
    await b.s.db.run(_seed_invocations([first, second]))
    real = b.rig.runtime.reload

    async def reload(agent_id: str, *args: Any, **kwargs: Any) -> Any:
        if agent_id == second.id:
            msg = "the reload breaks"
            raise RuntimeError(msg)
        return await real(agent_id, *args, **kwargs)

    monkeypatch.setattr(b.rig.runtime, "reload", reload)
    assert await b.rig.runtime.prestart() == 1
    assert set(b.rig.runtime.live_workers()) == {first.id}


async def test_a_waiting_check_of_a_new_agent_uses_the_entry_of_the_file(
    s: Sync,
) -> None:
    agent = await s.agent()
    waiting = DeclarationSync(
        s.db,
        scheduler=lambda: None,
        outputs=lambda: s.outputs,
        tool_names=lambda _: None,
    )
    tree = s.run_tree('entry = "control.main:run"\ninvocation = "typed"\n')
    plan = await waiting.prepare(agent, tree)
    assert plan.waiting
    assert (plan.entry, plan.invocation) == ("control.main:run", "typed")
    assert plan.declarations is None


@pytest.mark.parametrize("kind", ["time", "event", "output", "device"])
async def test_a_code_agent_cannot_create_an_item_that_agent_toml_owns(
    s: Sync, kind: str
) -> None:
    agent = await s.agent(tools__self=True)
    specs = {
        "time": {"type": "time", "cron": "0 4 * * *"},
        "event": {"type": "event", "entity_ids": ["sensor.lounge_temp"]},
        "output": {"key": "x", "name": "X", "platform": "sensor"},
        "device": {"key": "x", "name": "X"},
    }
    item_kind = "trigger" if kind in {"time", "event"} else kind
    result = await s.env.call(
        agent, "self.create", {"kind": item_kind, "spec": specs[kind]}
    )
    assert not result.ok
    assert result.error_code == "declared_in_agent_toml"
    assert await s.items(agent) == {}
    assert await s.output_specs(agent) == {}
    assert await _devices(s, agent) == {}


async def test_the_errors_of_one_event_have_a_total_size_cap(s: Sync) -> None:
    agent = await s.agent()
    text = "".join(
        f"[outputs.{chr(97 + n) * 400}]\nplatform = 'sensor'\nname = 'n'\n"
        for n in range(20)
    )
    plan, _ = await s.prepare(agent, text)
    assert plan.invalid is not None
    assert len(plan.invalid.messages) == 20
    [event] = await s.events(agent, INVALID)
    errors = event["detail"]["errors"]
    shown = errors[:-1]
    assert sum(len(e["loc"]) + len(e["msg"]) for e in shown) <= MAX_ERROR_CHARS
    assert errors[-1] == {"loc": "agent.toml", "msg": "more messages are not shown"}
    assert all(len(e["loc"]) <= MAX_LOC_CHARS for e in errors)


def test_the_output_text_of_the_client_library_points_to_agent_toml() -> None:
    text = render()["output.py"]
    assert "[outputs] of agent.toml" in text
    assert "self.create" not in text


# ------------------------------------------------------------ AC 5: links


async def _all_rows(db: Database) -> str:
    def dump(conn: Any) -> str:
        tables = [
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        ]
        rows = {}
        for table in tables:
            sql = f'SELECT * FROM "{table}"'  # noqa: S608 - names from sqlite_master
            rows[table] = [list(r) for r in conn.execute(sql)]
        return json.dumps(rows, default=str)

    return await db.run(dump)


@pytest.mark.parametrize("link", ["symlink", "hard_link"])
async def test_a_linked_agent_toml_is_never_read(
    b: Both, tmp_path: Path, link: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The file outside the tree is valid TOML with a unique marker. The app
    must not apply it, and no event, table or log line may hold the marker."""
    caplog.set_level(logging.DEBUG)
    marker = "markerc4d2e1"
    outside = tmp_path / "outside.toml"
    outside.write_text(
        f'entry = "{marker}:handle"\nwrong = "{marker}"\n'
        f'[[schedules]]\nid = "{marker}"\nevery_seconds = 600\n'
    )
    agent = await _code_agent(b)
    b.rig.handler(agent, "def handle(inv):\n    return {'log': 'ok'}\n")
    b.rig.write(agent, "agent.toml", 'entry = "agent:handle"\n')
    assert (await b.rig.invoke(agent, "a")).ok
    target = b.rig.tree(agent) / "agent.toml"
    target.unlink()
    if link == "symlink":
        target.symlink_to(outside)
    else:
        os.link(outside, target)
    assert await b.rig.runtime.reload(agent.id, "test") == "reloaded"
    assert (await b.rig.invoke(agent, "b")).record.log == "ok"
    found = await b.s.events(agent, INVALID)
    assert [e["detail"]["errors"] for e in found] == [
        [{"loc": "agent.toml", "msg": f"the app refused to read the file ({link})"}]
    ]
    assert await b.s.items(agent) == {}
    assert marker not in await _all_rows(b.s.db)
    assert marker not in caplog.text
    worker = b.rig.runtime.worker(agent.id)
    assert worker is not None
    assert not (worker.config.run_tree.code / "agent.toml").exists()


# ------------------------------------------------------------ AC 1: flag off


async def test_with_code_agents_off_the_app_reads_and_syncs_nothing(
    b: Both, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await _code_agent(b)
    b.rig.write(agent, "agent.toml", FIRST)
    calls: list[str] = []

    async def spy(*args: Any) -> Any:
        calls.append("prepare")
        raise AssertionError

    monkeypatch.setattr(b.s.sync, "prepare", spy)
    b.rig.flag[0] = False
    outcome = await b.rig.invoke(agent)
    assert not outcome.ok
    assert outcome.record.limit_name == "code_agents_off"
    assert await b.rig.runtime.reload(agent.id, "test", start_if_idle=True) == (
        "stopped"
    )
    assert calls == []
    assert await b.s.items(agent) == {}
    assert await b.s.output_specs(agent) == {}
    assert await b.s.events(agent) == []
    assert await b.s.sync.last_valid(agent.id) is None


def test_the_stored_form_holds_only_checked_values() -> None:
    decl = Declarations.from_data(
        "x", {"entry": "agent:handle", "invocation": "typed", "triggers": {}}
    )
    assert decl.invocation == "typed"
    assert decl.triggers == {}
    assert "wake" not in decl.to_data()


# ------------------------------------------------------ TASK-83: inputs

INPUTS = """
[inputs.too_cold]
platform = "button"
name = "Too cold"

[inputs.mode]
platform = "select"
name = "Mode"
options = ["eco", "comfort"]
initial = "eco"

[inputs.target]
platform = "number"
name = "Target"
min = 15
max = 25
step = 0.5

[inputs.boost]
platform = "switch"
name = "Boost"
"""


async def test_declared_inputs_apply_and_their_values_follow_the_file(
    s: Sync,
) -> None:
    """AC1: a declaration adds an input, a removed declaration removes it,
    and a value that a changed spec refuses goes."""
    seen: list[ChangeEvent] = []
    assert s.inputs._events is not None
    s.inputs._events.subscribe(seen.append)
    agent = await s.agent()
    lines = await s.apply(agent, INPUTS)
    assert lines == [
        "- input added: too_cold (button 'Too cold')",
        "- input added: mode (select 'Mode')",
        "- input added: target (number 'Target')",
        "- input added: boost (switch 'Boost')",
    ]
    assert [(e.topic, e.id) for e in seen] == [("inputs", agent.id)]
    assert [i["key"] for i in await s.inputs.link_inputs(agent.id)] == [
        "boost",
        "mode",
        "target",
        "too_cold",
    ]
    assert await s.inputs.values(agent.id) == {
        "boost": None,
        "mode": "eco",
        "target": None,
    }
    await s.inputs.set_value(agent.id, "mode", "comfort", user_id=None, context_id=None)
    await s.inputs.set_value(agent.id, "boost", True, user_id=None, context_id=None)
    await s.inputs.set_value(agent.id, "too_cold", None, user_id=None, context_id=None)
    # A reload with no change writes nothing and publishes nothing.
    seen.clear()
    assert await s.apply(agent, INPUTS) == []
    assert [e for e in seen if e.topic == "inputs"] == []

    changed = INPUTS.replace(
        'options = ["eco", "comfort"]', 'options = ["eco", "away"]'
    )
    changed = changed[: changed.index("[inputs.boost]")]
    lines = await s.apply(agent, changed)
    assert lines == ["- input removed: boost", "- input changed: mode (select 'Mode')"]
    assert await s.inputs.values(agent.id) == {"mode": "eco", "target": None}
    rows = await s.db.run(
        lambda c: c.execute(
            "SELECT key FROM code_input_values WHERE agent_id = ? ORDER BY key",
            (agent.id,),
        ).fetchall()
    )
    assert [r[0] for r in rows] == ["too_cold"]
    assert [e.topic for e in seen] == ["inputs"]


async def test_inputs_and_outputs_share_the_outputs_limit(s: Sync) -> None:
    agent = await s.agent(guardrails__max_outputs=2)
    await s.apply(
        agent,
        "[outputs.a]\nplatform='sensor'\nname='A'\n"
        "[inputs.b]\nplatform='button'\nname='B'",
    )
    found = await _refused_inputs(
        s,
        agent,
        "[outputs.a]\nplatform='sensor'\nname='A'\n"
        "[inputs.b]\nplatform='button'\nname='B'\n"
        "[inputs.c]\nplatform='button'\nname='C'",
    )
    assert [loc for loc, _ in found] == ["inputs"]
    # The last valid version stays: one output and one input.
    last = await s.sync.last_valid(agent.id)
    assert last is not None
    assert set(last.inputs) == {"b"}


async def test_the_platform_of_an_input_cannot_change(s: Sync) -> None:
    """Review N2: a new platform gives a new entity ID. As for an output,
    the agent must use a new key."""
    agent = await s.agent()
    await s.apply(agent, "[inputs.b]\nplatform='button'\nname='B'")
    found = await _refused_inputs(s, agent, "[inputs.b]\nplatform='switch'\nname='B'")
    assert found == [
        (
            "inputs.b.platform",
            "fixed_field: the platform of an input cannot change; use a new key",
        )
    ]
    last = await s.sync.last_valid(agent.id)
    assert last is not None
    assert last.inputs["b"]["platform"] == "button"


@pytest.mark.parametrize("bad", ["a\x00b", "line\nbreak", "x\u202ey"])
async def test_the_initial_text_of_an_input_is_safe_text(s: Sync, bad: str) -> None:
    """Review S2: the agent sets ``initial``, and HA shows it as the state.
    A control or format character fails like in a name or an option."""
    agent = await s.agent()
    text = f"[inputs.note]\nplatform='text'\nname='Note'\ninitial={json.dumps(bad)}"
    plan, _ = await s.prepare(agent, text)
    assert plan.declarations is None
    assert plan.invalid is not None
    assert any(
        m.loc.startswith("inputs") and "control or format character" in m.msg
        for m in plan.invalid.messages
    ), plan.invalid.messages


async def _refused_inputs(s: Sync, agent: Agent, text: str) -> list[tuple[str, str]]:
    plan, _ = await s.prepare(agent, text)
    assert plan.declarations is None
    assert plan.invalid is not None
    assert len(await s.events(agent, INVALID)) == 1
    return [(m.loc, m.msg) for m in plan.invalid.messages]


def test_the_link_size_of_the_inputs_has_a_bound() -> None:
    """The file size limit keeps the inputs small, but the check does not
    rely on it."""
    from hagent_app.agents.definition import Guardrails  # noqa: PLC0415
    from hagent_app.code.declarations import _check_inputs  # noqa: PLC0415

    options = [f"option {n:03d} " + "x" * 80 for n in range(40)]
    inputs = {
        f"k{n}": {"key": f"k{n}", "name": "A", "platform": "select", "options": options}
        for n in range(400)
    }
    decl = Declarations(
        sha256="0",
        entry="agent:handle",
        invocation="dict",
        triggers={},
        outputs={},
        llm_hidden=(),
        index_exclude=(),
        inputs=inputs,
    )
    found = _check_inputs(decl, Guardrails(max_outputs=500))
    assert [m.loc for m in found] == ["inputs"]
    assert "inputs_too_large" in found[0].msg


async def test_an_input_invocation_reaches_the_code_with_the_input_values(
    b: Both,
) -> None:
    """The code gets the kind ``input``, the input block, and the current
    value of each input in ``inputs`` (also in other invocations)."""
    agent = await _code_agent(b)
    b.rig.handler(
        agent,
        "from hagent import parse_invocation\n"
        "def handle(raw):\n"
        "    inv = parse_invocation(raw)\n"
        "    ref = getattr(inv, 'input', None)\n"
        "    return {'log': [inv.kind, None if ref is None else ref.model_dump(),"
        " inv.inputs]}\n",
    )
    b.rig.write(agent, "agent.toml", INPUTS)
    assert await b.rig.runtime.reload(agent.id, "test", start_if_idle=True) == (
        "reloaded"
    )
    change = await b.s.inputs.set_value(
        agent.id, "mode", "comfort", user_id="u1", context_id="c1"
    )
    block = {
        "id": "mode",
        "platform": "select",
        "value": "comfort",
        "user_id": "u1",
        "context_id": "c1",
        "at": change.value_at,
    }
    outcome = await b.rig.invoke(agent, source="input", caller={"input": block})
    assert outcome.ok, outcome.record
    values = {"boost": None, "mode": "comfort", "target": None}
    assert outcome.record.log == ["input", block, values]
    other = await b.rig.invoke(agent, "inv-2", source="event")
    assert other.ok, other.record
    assert other.record.log == ["event", None, values]


async def test_an_operator_decision_reaches_the_handler_code(b: Both) -> None:
    """TASK-86 AC #5: the decision of a request of the handler code starts
    an invocation with the kind ``operator`` and ``data.operator``."""
    agent = await _code_agent(b)
    b.rig.handler(
        agent,
        "from hagent import OperatorInvocation, parse_invocation\n"
        "def handle(raw):\n"
        "    inv = parse_invocation(raw)\n"
        "    assert isinstance(inv, OperatorInvocation)\n"
        "    return {'log': [inv.kind, inv.data['operator']]}\n",
    )
    decision = {
        "kind": "operator_approval",
        "request_id": "r" * 32,
        "status": "accepted",
        "tool": "ha.call_service",
        "result": {"ok": True, "data": None},
    }
    # The request that the removed delivery of TASK-86 built (TASK-159).
    outcome = await b.rig.invoke(
        agent,
        source="operator",
        data={"operator": decision},
        caller={"request_id": decision["request_id"]},
    )
    assert outcome.ok, outcome.record
    assert outcome.record.log == ["operator", decision]


REQUIRED = """
entry = "agent:handle"

[outputs.flow]
name = "Flow"
platform = "sensor"
required = {required}
"""


async def test_a_required_output_goes_through_the_real_sync(b: Both) -> None:
    """TASK-126: a reload stores the required outputs with the last valid
    version, and an edit of only ``required`` takes effect. An invocation
    that writes no output has no failure: the periodic check warns."""
    agent = await _code_agent(b)
    b.rig.handler(agent, "def handle(inv):\n    return {}\n")
    b.rig.write(agent, "agent.toml", REQUIRED.format(required="true"))
    assert await b.rig.runtime.reload(agent.id, "test", start_if_idle=True) == (
        "reloaded"
    )
    last = await b.s.sync.last_valid(agent.id)
    assert last is not None and last.required_outputs == {"flow": 300}
    outcome = await b.rig.invoke(agent, "a")
    assert outcome.ok and outcome.record.failure is None
    b.rig.write(agent, "agent.toml", REQUIRED.format(required="false"))
    assert await b.rig.runtime.reload(agent.id, "test") == "reloaded"
    last = await b.s.sync.last_valid(agent.id)
    assert last is not None and last.required_outputs == {}


async def test_a_stored_form_from_before_task_126_is_stored_again(b: Both) -> None:
    """A stored row of TASK-108 has no optional outputs, so it makes each
    output required. A reload of the same file stores the parsed form, so
    ``required = false`` takes effect without an edit of the file."""
    agent = await _code_agent(b)
    b.rig.handler(agent, "def handle(inv):\n    return {}\n")
    b.rig.write(agent, "agent.toml", REQUIRED.format(required="false"))
    assert await b.rig.runtime.reload(agent.id, "test", start_if_idle=True) == (
        "reloaded"
    )

    def make_old(conn: sqlite3.Connection) -> None:
        (data,) = conn.execute(
            "SELECT data FROM code_declarations WHERE agent_id = ?", (agent.id,)
        ).fetchone()
        old = json.loads(data)
        for name in ("optional_outputs", "freshness", "output_stale_after"):
            del old[name]
        old["required_outputs"] = {}
        conn.execute(
            "UPDATE code_declarations SET data = ? WHERE agent_id = ?",
            (json.dumps(old), agent.id),
        )

    await b.rig.db.run(make_old)
    last = await b.s.sync.last_valid(agent.id)
    assert last is not None and last.required_outputs == {"flow": 300}
    assert await b.rig.runtime.reload(agent.id, "test") == "reloaded"
    last = await b.s.sync.last_valid(agent.id)
    assert last is not None and last.required_outputs == {}


async def _devices(s: Sync, agent: Agent) -> dict[str, dict[str, Any]]:
    return {k: r.spec for k, r in (await s.outputs.device_specs(agent.id)).items()}


DEV_A = "[devices.a]\nname='A'\n"
DEV_B = "[devices.b]\nname='B'\nsuggested_area='hall'\n"
OUT_ON = "[outputs.flow]\nplatform='sensor'\nname='Flow'\ndevice='{}'\n"


async def test_declared_devices_are_created_changed_and_removed(s: Sync) -> None:
    """TASK-137: the sync creates a device before an output names it, and
    deletes a stray device only after its outputs moved away."""
    agent = await s.agent()
    lines = await s.apply(agent, DEV_A + OUT_ON.format("a"))
    assert lines[0] == "- device added: a ('A')"
    assert (await s.output_specs(agent))["flow"]["device"] == "a"
    assert set(await _devices(s, agent)) == {"a"}

    # Swap: the file drops device a and moves the output to the new b.
    lines = await s.apply(agent, DEV_B + OUT_ON.format("b"))
    assert lines == [
        "- device added: b ('B')",
        "- output changed: flow (sensor 'Flow')",
        "- device removed: a",
    ]
    assert (await s.output_specs(agent))["flow"]["device"] == "b"
    assert await _devices(s, agent) == {
        "b": {"key": "b", "name": "B", "suggested_area": "hall"}
    }

    # A changed device, and an unused stray device goes first.
    lines = await s.apply(
        agent,
        "[devices.b]\nname='B2'\n"
        + "[outputs.flow]\nplatform='sensor'\nname='Flow'\ndevice='b'\n",
    )
    assert lines == ["- device changed: b ('B2')"]
    lines = await s.apply(agent, "[outputs.flow]\nplatform='sensor'\nname='Flow'\n")
    assert lines == ["- output changed: flow (sensor 'Flow')", "- device removed: b"]
    assert await _devices(s, agent) == {}
    # A reload with no change writes nothing.
    assert (
        await s.apply(agent, "[outputs.flow]\nplatform='sensor'\nname='Flow'\n") == []
    )


async def test_a_device_that_the_self_tools_made_is_stray(s: Sync) -> None:
    agent = await s.agent()
    await s.outputs.create(agent.id, "device", {"key": "x", "name": "X"})
    lines = await s.apply(agent, DEV_A)
    assert lines == ["- device removed: x", "- device added: a ('A')"]


async def test_the_self_tools_manage_devices_on_the_production_route(s: Sync) -> None:
    """TASK-137: a pipeline agent reaches the kind device through the
    scheduler state store, the route of the app. Another agent gets
    not_owner, and the device stays."""
    owner = await s.env.agent(tools__self=True, name="Owner")
    intruder = await s.env.agent(tools__self=True, name="Intruder")
    spec = {"key": "bed", "name": "Bed"}
    created = await s.env.call(owner, "self.create", {"kind": "device", "spec": spec})
    assert created.ok, created.error
    device_id = created.data["id"]
    output = {"key": "t", "name": "T", "platform": "sensor", "device": "bed"}
    made = await s.env.call(owner, "self.create", {"kind": "output", "spec": output})
    assert made.ok, made.error
    for tool, args in [
        ("self.update", {"kind": "device", "item_id": device_id, "spec": spec}),
        ("self.delete", {"kind": "device", "item_id": device_id}),
    ]:
        result = await s.env.call(intruder, tool, args)
        assert result.error_code == "not_owner"
    result = await s.env.call(
        owner, "self.delete", {"kind": "device", "item_id": device_id}
    )
    assert result.error_code == "device_in_use"
    listed = await s.env.call(owner, "self.list", {"kind": "device"})
    assert [d["key"] for d in listed.data] == ["bed"]
    assert await _devices(s, owner) == {"bed": spec}
