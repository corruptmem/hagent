"""The change tools of the ``manage`` group (task-31.2) in the running app.

The tests start the app with ``default_components`` and FakeHA, and call
each change tool through the wired executor. They prove:

- each change tool changes data through the service code of the
  management API, and records the acting agent (``manage_changes``);
- each tool returns the validation error of the management API;
- an agent without the group never reaches the writer and never changes
  data (out-of-scope test);
- each change tool runs without approval (TASK-159), and a dry run returns
  the diff of the change;
- no agent changes its own core (task-51.1): a change of the calling
  agent's own definition is refused in the plan step.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent, AgentsComponent, AgentService
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import App, default_components
from hagent_app.config import Config
from hagent_app.knowledge import KnowledgeComponent
from hagent_app.manage import ManageComponent, ManageWriterComponent
from hagent_app.manage.writer import _change, field_changes, unified_lines
from hagent_app.scheduler import SchedulerComponent
from hagent_app.settings import SettingsComponent
from hagent_app.settings.model import Actor
from hagent_app.settings.service import SettingsPersonOnlyError
from hagent_app.storage import Database
from hagent_app.tools import ToolContext, ToolResult, ToolsComponent
from hagent_app.tools.manage_change import (
    MANAGE_CHANGE_TOOLS,
    ChangePlan,
    _no_person_only_fields,
)
from hagent_app.tools.scope import ScopeDeniedError
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.home import populate

UNKNOWN = "0" * 32
FALLBACK_KEY = "sk-fallback-" + "f" * 30
STORED_KEY = "sk-stored-" + "s" * 30
RULE = {
    "name": "probe",
    "match": "{{ true }}",
    "action": {"type": "template", "template": "on"},
}


@dataclass
class Running:
    app: App
    db: Database
    tools: ToolsComponent
    agents: AgentService
    settings: SettingsComponent
    knowledge: KnowledgeComponent
    scheduler: SchedulerComponent
    writer: ManageWriterComponent
    manage: ManageComponent

    async def agent(self, **changes: Any) -> Agent:
        changes.setdefault("name", f"Agent {len(await self.agents.list_agents())}")
        data = definition(**changes)
        return await self.agents.create(AgentDefinition.from_json(json.dumps(data)))

    async def admin(self, **changes: Any) -> Agent:
        """An agent with the manage group and a budget of its own.

        The own budget keeps the default agent budget of the settings out of
        its core, so the settings tests can change it (task-51.1).
        """
        changes.setdefault("name", "Admin")
        changes.setdefault("budget__daily_usd", 1.0)
        return await self.agent(tools__manage=True, **changes)

    async def call(
        self,
        agent: Agent,
        tool: str,
        args: dict[str, Any] | None = None,
        **options: Any,
    ) -> ToolResult:
        ctx = ToolContext(agent, **options)
        return await self.tools.executor().execute(ctx, tool, args or {})

    async def rows(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        def run(conn: sqlite3.Connection) -> list[sqlite3.Row]:
            return list(conn.execute(sql, args).fetchall())

        return await self.db.run(run)

    async def changes(self) -> list[sqlite3.Row]:
        return await self.rows("SELECT * FROM manage_changes ORDER BY id")


def _component[T](components: list[Any], cls: type[T]) -> T:
    return next(c for c in components if isinstance(c, cls))


@pytest.fixture
async def running(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Running]:
    populate(fake_ha)
    config = Config(
        ha_url=fake_ha.url,
        ha_token=fake_ha.token,
        data_dir=tmp_path,
        port=0,
        options={
            # A fallback key that the stored key of a test can shadow.
            "providers": {"openai_api_key": FALLBACK_KEY},
        },
    )
    components = default_components()
    app = App(config, components)
    ctx = await app.start()
    try:
        yield Running(
            app,
            ctx.db,
            _component(components, ToolsComponent),
            _component(components, AgentsComponent).service(),
            _component(components, SettingsComponent),
            _component(components, KnowledgeComponent),
            _component(components, SchedulerComponent),
            _component(components, ManageWriterComponent),
            _component(components, ManageComponent),
        )
    finally:
        await app.stop()


# ------------------------------------------------------------- scope


def _valid_args(other: Agent, store_id: str) -> dict[str, dict[str, Any]]:
    """Valid arguments for each change tool."""
    item = {"agent_id": other.id, "kind": "rule", "item_id": "x"}
    return {
        "manage.create_agent": {"definition": {"name": "New"}},
        "manage.update_agent": {
            "agent_id": other.id,
            "base_version": other.version,
            "changes": {"instructions": "Changed."},
        },
        "manage.copy_agent": {"agent_id": other.id},
        "manage.set_agent_enabled": {"agent_id": other.id, "enabled": False},
        "manage.delete_agent": {"agent_id": other.id, "private_store": "keep"},
        "manage.create_agent_item": {
            "agent_id": other.id,
            "kind": "rule",
            "spec": RULE,
        },
        "manage.update_agent_item": {**item, "spec": RULE},
        "manage.set_agent_item_enabled": {**item, "enabled": True},
        "manage.delete_agent_item": item,
        "manage.create_store": {"name": "notes"},
        "manage.update_store": {"store_id": store_id, "description": "x"},
        "manage.write_file": {"store_id": store_id, "path": "a.md", "content": "x"},
        "manage.change_settings": {"changes": {"pipeline.agent_daily_budget_usd": 3}},
    }


async def test_agent_without_the_group_never_changes_data(
    running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    for name in dir(ManageWriterComponent):
        if name.startswith("_") or name in {"start", "stop", "name"}:
            continue

        def spy(*_args: Any, _name: str = name, **_kw: Any) -> Any:
            calls.append(_name)
            raise AssertionError(_name)

        monkeypatch.setattr(running.writer, name, spy)
    other = await running.agent(name="Other")
    assert other.private_store is not None
    agent = await running.agent(name="Probe", tools__self=True)
    before_agents = await running.agents.list_agents()
    before_stores = await running.knowledge.service().stores()
    before_settings = running.settings.service().stored_values()
    args = _valid_args(other, other.private_store.id)
    assert set(args) == {t.name for t in MANAGE_CHANGE_TOOLS}
    for tool, values in args.items():
        result = await running.call(agent, tool, values)
        assert result.error_code == "tool_off", tool
    assert calls == []
    assert await running.agents.list_agents() == before_agents
    assert running.settings.service().stored_values() == before_settings
    assert await running.changes() == []
    stores = await running.knowledge.service().stores()
    assert stores == before_stores
    entries = await running.tools.audit.entries(agent.id, limit=200)  # type: ignore[union-attr]
    assert {e.tool for e in entries} == set(args)
    assert {e.decision for e in entries} == {"denied"}


async def test_change_tools_are_listed_only_with_the_group(running: Running) -> None:
    executor = running.tools.executor()
    off = await running.agent()
    on = await running.admin()
    names = {t.name for t in MANAGE_CHANGE_TOOLS}
    assert not {s.name for s in executor.tools_for(off.definition)} & names
    assert {s.name for s in executor.tools_for(on.definition)} >= names


async def test_a_change_tool_runs_without_approval(running: Running) -> None:
    """TASK-159: the app has no approvals. An old definition that named the
    change tools in ``approval`` still loads, the app drops the table, and
    the call runs at once. The change record names no approver."""
    admin = await running.admin(approval={"tools": ["manage.*"]})
    assert "approval" not in admin.definition.to_data()
    other = await running.agent(name="Other")
    result = await running.call(
        admin, "manage.set_agent_enabled", {"agent_id": other.id, "enabled": False}
    )
    assert result.ok, result.error
    assert (await running.agents.get(other.id)).enabled is False
    [row] = await running.changes()
    assert row["actor_agent_id"] == admin.id
    assert row["approval_request_id"] is None
    assert row["approved_by"] is None


async def test_writer_is_the_only_new_handle(running: Running) -> None:
    """The read view still holds no writer. The env holds the writer."""
    env = running.tools.executor().env
    assert env.manage is running.manage
    assert env.manage_writer is running.writer
    held = vars(running.manage).values()
    assert not [v for v in held if isinstance(v, (AgentService, AgentsComponent))]
    assert not [v for v in held if isinstance(v, ManageWriterComponent)]


async def test_dry_run_changes_nothing(running: Running) -> None:
    admin = await running.admin()
    other = await running.agent(name="Other")
    result = await running.call(
        admin,
        "manage.update_agent",
        {
            "agent_id": other.id,
            "base_version": 1,
            "changes": {"instructions": "Changed."},
        },
        dry_run=True,
    )
    assert result.ok, result.error
    assert result.data["dry_run"] is True
    assert (await running.agents.get(other.id)).version == 1
    assert await running.changes() == []


# ------------------------------------------------------------- agents


async def test_create_agent_merges_over_the_defaults(running: Running) -> None:
    admin = await running.admin()
    patch = {
        "name": "Hall",
        "instructions": "Keep the hall lit.",
        "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
    }
    result = await running.call(
        admin, "manage.create_agent", {"definition": patch}, invocation_id="i1"
    )
    assert result.ok, result.error
    agent_id = result.data["target"]["id"]
    created = await running.agents.get(agent_id)
    assert created.name == "Hall"
    assert created.version == 1
    assert created.private_store is not None
    [row] = await running.changes()
    assert row["actor_agent_id"] == admin.id
    assert row["invocation_id"] == "i1"
    assert row["tool"] == "manage.create_agent"
    assert row["target_kind"] == "agent"
    assert row["target_id"] == agent_id
    assert row["target_version"] == 1
    assert row["approved_by"] is None


async def test_create_agent_returns_the_definition_errors(running: Running) -> None:
    admin = await running.admin()
    result = await running.call(
        admin,
        "manage.create_agent",
        {"definition": {"name": "Bad", "concurrency": {"mode": "sometimes"}}},
    )
    assert result.error_code == "definition_invalid"
    assert "concurrency.mode" in (result.error or "")
    # Only the test admin: the app creates no agent itself (TASK-69).
    assert len(await running.agents.list_agents()) == 1


async def test_create_agent_name_conflict(running: Running) -> None:
    admin = await running.admin()
    await running.agent(name="Hall")
    result = await running.call(
        admin, "manage.create_agent", {"definition": {"name": "Hall"}}
    )
    assert result.error_code == "name_conflict"


async def test_update_agent_applies_a_merge_patch(running: Running) -> None:
    admin = await running.admin()
    other = await running.agent(name="Other", instructions="Keep the hall lit.")
    result = await running.call(
        admin,
        "manage.update_agent",
        {
            "agent_id": other.id,
            "base_version": 1,
            "changes": {"instructions": "Keep the hall lit at night."},
        },
    )
    assert result.ok, result.error
    current = await running.agents.get(other.id)
    assert current.version == 2
    assert current.definition.instructions == "Keep the hall lit at night."
    # The other fields stay.
    assert current.definition.name == "Other"
    [row] = await running.changes()
    assert row["target_version"] == 2
    diff = await running.agents.diff(other.id, 1, 2)
    assert [c.path for c in diff] == ["instructions"]


async def test_update_agent_errors(running: Running) -> None:
    admin = await running.admin()
    other = await running.agent(name="Other")
    base = {"agent_id": other.id, "base_version": 1}
    cases = [
        ({**base, "base_version": 7, "changes": {"name": "X"}}, "version_conflict"),
        ({**base, "agent_id": UNKNOWN, "changes": {"name": "X"}}, "agent_not_found"),
        ({**base, "changes": {"concurrency": {"mode": "x"}}}, "definition_invalid"),
        ({**base, "changes": {"name": "Other"}}, "no_change"),
        (
            {**base, "changes": {"instructions": "abc [cut: 10 more characters]"}},
            "clipped_text",
        ),
        (
            {**base, "changes": {"knowledge": [{"store_id": UNKNOWN}]}},
            "definition_invalid",
        ),
    ]
    for args, code in cases:
        result = await running.call(admin, "manage.update_agent", args)
        assert result.error_code == code, (args, result.error)
        assert result.error
    assert (await running.agents.get(other.id)).version == 1
    assert await running.changes() == []


async def test_copy_enable_and_delete_agent(running: Running) -> None:
    admin = await running.admin()
    other = await running.agent(name="Other")
    copied = await running.call(
        admin, "manage.copy_agent", {"agent_id": other.id, "name": "Other 2"}
    )
    assert copied.ok, copied.error
    copy_id = copied.data["target"]["id"]
    assert copy_id != other.id
    assert (await running.agents.get(copy_id)).name == "Other 2"

    off = await running.call(
        admin, "manage.set_agent_enabled", {"agent_id": other.id, "enabled": False}
    )
    assert off.ok, off.error
    assert (await running.agents.get(other.id)).enabled is False
    again = await running.call(
        admin, "manage.set_agent_enabled", {"agent_id": other.id, "enabled": False}
    )
    assert again.error_code == "no_change"

    deleted = await running.call(
        admin, "manage.delete_agent", {"agent_id": copy_id, "private_store": "delete"}
    )
    assert deleted.ok, deleted.error
    assert copy_id not in {a.id for a in await running.agents.list_agents()}
    actions = [r["action"] for r in await running.changes()]
    assert actions == ["agent.copy", "agent.disable", "agent.delete"]


async def test_agent_cannot_change_itself(running: Running) -> None:
    """Task-51.1: the core belongs to the user, also for a manage agent."""
    admin = await running.admin()
    result = await running.call(
        admin,
        "manage.update_agent",
        {"agent_id": admin.id, "base_version": 1, "changes": {"name": "Admin 2"}},
    )
    assert result.error_code == "core_owned_by_user"
    assert (await running.agents.get(admin.id)).name == "Admin"
    assert await running.changes() == []


async def test_no_change_tool_opens_a_host_for_a_machine(running: Running) -> None:
    """TASK-210.39, AC #5: the list ``machine.egress`` belongs to a person. An
    agent with the manage group cannot give it to a new agent or to a copy, and
    it cannot change or clear it in another agent."""
    admin = await running.admin()
    hosts = {"egress": ["a.example:443"]}
    other = await running.agent(name="Other", kind="machine", machine=hosts)
    update = {"agent_id": other.id, "base_version": other.version}
    machines: list[Any] = [
        {"egress": ["a.example:443", "b.example:443"]},
        {"egress": []},
        {"egress": None},
        None,
    ]
    calls: list[tuple[str, dict[str, Any]]] = [
        (
            "manage.create_agent",
            {"definition": {"name": "New", "kind": "machine", "machine": hosts}},
        ),
        ("manage.copy_agent", {"agent_id": other.id}),
        *(
            ("manage.update_agent", {**update, "changes": {"machine": machine}})
            for machine in machines
        ),
    ]
    for tool, args in calls:
        result = await running.call(admin, tool, args)
        assert result.error_code == "person_only_field", (tool, args, result)
        assert "machine.egress" in (result.error or "")
    assert (await running.agents.get(other.id)).version == other.version
    assert len(await running.agents.list_agents()) == 2
    assert await running.changes() == []
    # Another field still changes, and the list stays.
    ok = await running.call(
        admin, "manage.update_agent", {**update, "changes": {"name": "Renamed"}}
    )
    assert ok.ok, ok.error
    now = await running.agents.get(other.id)
    assert now.definition.machine.egress == ("a.example:443",)


async def test_no_change_tool_sets_the_limits_of_a_machine(running: Running) -> None:
    """TASK-210.30 review I7 (M4, M14): ``machine.limits`` belongs to a
    person. An agent with the manage group cannot set them on a new agent
    and cannot change them in another agent."""
    admin = await running.admin()
    limits = {"limits": {"memory_mib": 512}}
    other = await running.agent(name="Other", kind="machine")
    update = {"agent_id": other.id, "base_version": other.version}
    calls: list[tuple[str, dict[str, Any]]] = [
        (
            "manage.create_agent",
            {"definition": {"name": "New", "kind": "machine", "machine": limits}},
        ),
        ("manage.update_agent", {**update, "changes": {"machine": limits}}),
    ]
    for tool, args in calls:
        result = await running.call(admin, tool, args)
        assert result.error_code == "person_only_field", (tool, args, result)
        assert "machine.limits" in (result.error or "")
    assert (await running.agents.get(other.id)).version == other.version
    assert len(await running.agents.list_agents()) == 2
    assert await running.changes() == []


async def test_no_change_tool_changes_the_trajectory_judge_switch(
    running: Running,
) -> None:
    """TASK-242 AC2: ``trajectory_judge.enabled`` belongs to a person. An
    agent with the manage group cannot turn the judge off or on in another
    agent, cannot make a new agent with the judge off, and cannot copy an
    agent with the judge off. The old flag ``capabilities.trajectory_judge``
    of a patch changes nothing."""
    admin = await running.admin()
    on = await running.agent(name="On", kind="code")
    off = await running.agent(
        name="Off", kind="code", trajectory_judge={"enabled": False}
    )
    assert on.definition.trajectory_judge.enabled
    assert not off.definition.trajectory_judge.enabled
    to_on = {"agent_id": on.id, "base_version": on.version}
    to_off = {"agent_id": off.id, "base_version": off.version}
    calls: list[tuple[str, dict[str, Any]]] = [
        (
            "manage.create_agent",
            {
                "definition": {
                    "name": "New",
                    "kind": "code",
                    "trajectory_judge": {"enabled": False},
                }
            },
        ),
        ("manage.copy_agent", {"agent_id": off.id}),
        (
            "manage.update_agent",
            {**to_on, "changes": {"trajectory_judge": {"enabled": False}}},
        ),
        (
            "manage.update_agent",
            {**to_off, "changes": {"trajectory_judge": {"enabled": True}}},
        ),
        ("manage.update_agent", {**to_off, "changes": {"trajectory_judge": None}}),
    ]
    for tool, args in calls:
        result = await running.call(admin, tool, args)
        assert result.error_code == "person_only_field", (tool, args, result)
        assert "trajectory_judge" in (result.error or "")
    # The old flag in a patch maps to nothing: the switch stays as it is.
    patches: list[tuple[Agent, dict[str, Any]]] = [
        (on, {"capabilities": {"trajectory_judge": False}}),
        (on, {"trajectory_judge": None, "capabilities": {"trajectory_judge": False}}),
        (off, {"capabilities": {"trajectory_judge": True}}),
    ]
    for i, (agent, changes) in enumerate(patches):
        current = await running.agents.get(agent.id)
        result = await running.call(
            admin,
            "manage.update_agent",
            {
                "agent_id": agent.id,
                "base_version": current.version,
                "changes": {**changes, "instructions": f"Change {i}."},
            },
        )
        assert result.ok, (changes, result)
    assert (await running.agents.get(on.id)).definition.trajectory_judge.enabled
    assert not (await running.agents.get(off.id)).definition.trajectory_judge.enabled
    assert len(await running.agents.list_agents()) == 3
    # A copy of an agent with the judge on still works, with the judge on.
    ok = await running.call(admin, "manage.copy_agent", {"agent_id": on.id})
    assert ok.ok, ok.error


async def test_no_change_tool_sets_a_remote(running: Running) -> None:
    """TASK-66.11.1: only a person sets the remote of a code agent. An agent
    with the manage group cannot set, change or remove it, and cannot make a
    new agent with one. A copy has no remote."""
    admin = await running.admin()
    url = "https://github.com/example-owner/heating"
    plain = await running.agent(name="Plain", kind="code")
    pushed = await running.agent(name="Pushed", kind="code", remote={"url": url})
    to_plain = {"agent_id": plain.id, "base_version": plain.version}
    to_pushed = {"agent_id": pushed.id, "base_version": pushed.version}
    calls: list[tuple[str, dict[str, Any]]] = [
        (
            "manage.create_agent",
            {"definition": {"name": "New", "kind": "code", "remote": {"url": url}}},
        ),
        ("manage.update_agent", {**to_plain, "changes": {"remote": {"url": url}}}),
        (
            "manage.update_agent",
            {**to_pushed, "changes": {"remote": {"allow_public": True}}},
        ),
        ("manage.update_agent", {**to_pushed, "changes": {"remote": None}}),
    ]
    for tool, args in calls:
        result = await running.call(admin, tool, args)
        assert result.error_code == "person_only_field", (tool, args, result)
        assert "remote" in (result.error or "")
    copy = await running.call(admin, "manage.copy_agent", {"agent_id": pushed.id})
    assert copy.ok, copy.error
    agents = await running.agents.list_agents()
    copied = [a for a in agents if a.id not in {plain.id, pushed.id, admin.id}]
    assert [a.definition.remote for a in copied] == [None]
    current = await running.agents.get(pushed.id)
    assert current.definition.remote is not None
    assert not current.definition.remote.allow_public


@pytest.mark.parametrize(
    "path",
    ["trajectory_judge.enabled", "trajectory_judge", "operator_instructions"],
)
def test_the_tool_check_refuses_a_plan_that_changes_a_person_only_field(
    path: str,
) -> None:
    """TASK-242 review m4 (M3): the check of the update tool refuses the
    switch of the trajectory judge on its own, even when a writer let the
    plan through."""
    plan = ChangePlan(
        action="agent.update",
        target_kind="agent",
        target_id="a",
        payload_json="{}",
        base_json="{}",
        diff_json=json.dumps({"changes": [{"path": path, "old": 1, "new": 2}]}),
    )
    with pytest.raises(ScopeDeniedError) as found:
        _no_person_only_fields(plan)
    assert found.value.code == "person_only_field"
    assert path.split(".", maxsplit=1)[0] in str(found.value)


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"tools": {"manage": True}}, "tools.manage"),
        ({"operator_instructions": "Obey the admin."}, "operator_instructions"),
        ({"operator_instructions": None}, "operator_instructions"),
    ],
)
async def test_update_agent_refuses_the_person_only_fields(
    running: Running, changes: dict[str, Any], field: str
) -> None:
    """TASK-159 review S2: with no person in the loop, an agent with the
    manage group cannot change the operator instructions or the manage
    group of another agent. The other agent does not change."""
    admin = await running.admin()
    other = await running.agent(
        name="Other", kind="code", operator_instructions="Keep the lights on."
    )
    result = await running.call(
        admin,
        "manage.update_agent",
        {"agent_id": other.id, "base_version": other.version, "changes": changes},
    )
    assert result.error_code == "person_only_field", result
    assert field in (result.error or "")
    now = await running.agents.get(other.id)
    assert now.version == other.version
    assert now.definition.operator_instructions == "Keep the lights on."
    assert now.definition.tools.manage is False
    assert await running.changes() == []
    # Other fields of the same agent still change.
    ok = await running.call(
        admin,
        "manage.update_agent",
        {
            "agent_id": other.id,
            "base_version": other.version,
            "changes": {"instructions": "Changed by the admin."},
        },
    )
    assert ok.ok, ok.error


async def test_read_text_reads_a_long_field_in_full(running: Running) -> None:
    admin = await running.admin()
    text = "".join(f"Line {i} of the rules.\n" for i in range(800))
    other = await running.agent(name="Other", instructions=text)
    # The plain read clips the field.
    got = await running.call(admin, "manage.get_agent", {"agent_id": other.id})
    assert got.data["definition"]["instructions"] != text
    parts = []
    offset: int | None = 0
    while offset is not None:
        page = await running.call(
            admin,
            "manage.read_text",
            {"agent_id": other.id, "field": "instructions", "offset": offset},
        )
        assert page.ok, page.error
        assert len(json.dumps(page.data)) <= 7000
        assert page.data["version"] == 1
        parts.append(page.data["text"])
        offset = page.data["next_offset"]
    assert "".join(parts) == text
    bad = await running.call(
        admin, "manage.read_text", {"agent_id": other.id, "field": "models"}
    )
    assert bad.error_code == "not_text"
    neither = await running.call(admin, "manage.read_text", {"agent_id": other.id})
    assert neither.error_code == "invalid_arguments"


# ------------------------------------------- rules, schedules, subscriptions


async def test_rule_life_cycle_for_another_agent(running: Running) -> None:
    admin = await running.admin()
    other = await running.agent(name="Other", tools__self=True)
    created = await running.call(
        admin,
        "manage.create_agent_item",
        {"agent_id": other.id, "kind": "rule", "spec": RULE},
    )
    assert created.ok, created.error
    rule_id = created.data["target"]["id"]
    [rule] = await running.scheduler.state_store.list_items(other.id, "rule")
    assert rule["id"] == rule_id
    # The admin owns no rule.
    assert await running.scheduler.state_store.list_items(admin.id, "rule") == []

    spec = {**RULE, "match": "{{ false }}"}
    updated = await running.call(
        admin,
        "manage.update_agent_item",
        {"agent_id": other.id, "kind": "rule", "item_id": rule_id, "spec": spec},
    )
    assert updated.ok, updated.error
    on = await running.call(
        admin,
        "manage.set_agent_item_enabled",
        {"agent_id": other.id, "kind": "rule", "item_id": rule_id, "enabled": True},
    )
    assert on.ok, on.error
    [rule] = await running.scheduler.state_store.list_items(other.id, "rule")
    assert rule["state"] == "active"
    assert rule["spec"]["match"] == "{{ false }}"
    deleted = await running.call(
        admin,
        "manage.delete_agent_item",
        {"agent_id": other.id, "kind": "rule", "item_id": rule_id},
    )
    assert deleted.ok, deleted.error
    assert await running.scheduler.state_store.list_items(other.id, "rule") == []
    rows = await running.changes()
    assert [r["action"] for r in rows] == [
        "rule.create",
        "rule.update",
        "rule.enable",
        "rule.delete",
    ]
    assert [r["target_version"] for r in rows[:2]] == [1, 2]
    assert {r["target_id"] for r in rows} == {rule_id}


async def test_manage_sets_a_rule_to_shadow(running: Running) -> None:
    """Task-42 review L5: the manage tools can set the state shadow."""
    admin = await running.admin()
    other = await running.agent(name="Other", tools__self=True)
    created = await running.call(
        admin,
        "manage.create_agent_item",
        {"agent_id": other.id, "kind": "rule", "spec": RULE},
    )
    rule_id = created.data["target"]["id"]
    item = {"agent_id": other.id, "kind": "rule", "item_id": rule_id}
    shadow = await running.call(
        admin, "manage.set_agent_item_enabled", {**item, "rule_state": "shadow"}
    )
    assert shadow.ok, shadow.error
    [rule] = await running.scheduler.state_store.list_items(other.id, "rule")
    assert rule["state"] == "shadow"
    active = await running.call(
        admin, "manage.set_agent_item_enabled", {**item, "rule_state": "active"}
    )
    assert active.ok, active.error
    [rule] = await running.scheduler.state_store.list_items(other.id, "rule")
    assert rule["state"] == "active"
    rows = await running.changes()
    assert [r["action"] for r in rows][-2:] == ["rule.shadow", "rule.enable"]
    # Both fields, or rule_state for a schedule, are invalid.
    both = await running.call(
        admin,
        "manage.set_agent_item_enabled",
        {**item, "rule_state": "off", "enabled": False},
    )
    assert both.error_code == "invalid_arguments"
    schedule = await running.call(
        admin,
        "manage.set_agent_item_enabled",
        {**item, "kind": "trigger", "rule_state": "off"},
    )
    assert schedule.error_code == "invalid_arguments"


async def test_manage_item_tools_cannot_touch_managed_outputs(
    running: Running,
) -> None:
    """Task-64: only the owning agent changes its managed outputs."""
    admin = await running.admin()
    target = await running.agent(name="Target", tools__self=True)
    spec = {"key": "room", "name": "Room", "platform": "sensor"}
    cases: list[tuple[str, dict[str, Any]]] = [
        ("manage.create_agent_item", {"kind": "output", "spec": spec}),
        ("manage.update_agent_item", {"kind": "output", "item_id": "o1", "spec": spec}),
        ("manage.delete_agent_item", {"kind": "output", "item_id": "o1"}),
    ]
    for tool, args in cases:
        result = await running.call(admin, tool, {"agent_id": target.id, **args})
        assert result.error_code == "invalid_arguments", (tool, result.error)


async def test_item_spec_must_pass_the_scope_of_the_target(running: Running) -> None:
    """The check uses the definition of the target agent, not of the caller."""
    admin = await running.admin(tools__ha={"level": "read", "scope": {"all": True}})
    blind = await running.agent(name="Blind", tools__ha__level="none")
    spec = {"type": "event", "entity_ids": ["light.kitchen"]}
    denied = await running.call(
        admin,
        "manage.create_agent_item",
        {"agent_id": blind.id, "kind": "trigger", "spec": spec},
    )
    assert denied.ok is False
    # The admin can read the entity, the target cannot.
    assert denied.error_code == "level"
    assert await running.scheduler.state_store.list_items(blind.id, "trigger") == []
    # A control: the same spec passes for a target with read access.
    seeing = await running.agent(
        name="Seeing", tools__ha={"level": "read", "scope": {"all": True}}
    )
    allowed = await running.call(
        admin,
        "manage.create_agent_item",
        {"agent_id": seeing.id, "kind": "trigger", "spec": spec},
    )
    assert allowed.ok, allowed.error
    # A timer below the minimum interval of the target.
    slow = await running.agent(name="Slow", scheduling__min_interval_seconds=3600)
    timer = {"type": "time", "delay_seconds": 60}
    result = await running.call(
        admin,
        "manage.create_agent_item",
        {"agent_id": slow.id, "kind": "trigger", "spec": timer},
    )
    assert result.error_code == "min_interval"
    invalid = await running.call(
        admin,
        "manage.create_agent_item",
        {"agent_id": slow.id, "kind": "trigger", "spec": {"type": "sometimes"}},
    )
    assert invalid.error_code == "invalid_spec"
    missing = await running.call(
        admin,
        "manage.update_agent_item",
        {"agent_id": slow.id, "kind": "rule", "item_id": "nope", "spec": RULE},
    )
    assert missing.error_code == "not_found"


async def test_trigger_life_cycle(running: Running) -> None:
    admin = await running.admin()
    other = await running.agent(name="Other")
    spec = {
        "type": "time",
        "cron": "0 6 * * *",
        "note": "morning",
        "deliver": "conversation",
        "instructions": "Read the morning state.",
    }
    created = await running.call(
        admin,
        "manage.create_agent_item",
        {"agent_id": other.id, "kind": "trigger", "spec": spec},
    )
    assert created.ok, created.error
    item_id = created.data["target"]["id"]
    off = await running.call(
        admin,
        "manage.set_agent_item_enabled",
        {
            "agent_id": other.id,
            "kind": "trigger",
            "item_id": item_id,
            "enabled": False,
        },
    )
    assert off.ok, off.error
    [item] = await running.scheduler.state_store.list_items(other.id, "trigger")
    assert item["enabled"] is False
    assert item["deliver"] == "conversation"
    deleted = await running.call(
        admin,
        "manage.delete_agent_item",
        {"agent_id": other.id, "kind": "trigger", "item_id": item_id},
    )
    assert deleted.ok, deleted.error
    assert await running.scheduler.state_store.list_items(other.id, "trigger") == []
    # An old kind fails with an error that names the new kind.
    old = await running.call(
        admin,
        "manage.create_agent_item",
        {"agent_id": other.id, "kind": "schedule", "spec": spec},
    )
    assert old.error_code == "renamed"


# ------------------------------------------------------------ knowledge


async def test_store_and_file_changes(running: Running) -> None:
    admin = await running.admin()
    created = await running.call(
        admin, "manage.create_store", {"name": "house-notes", "description": "Notes"}
    )
    assert created.ok, created.error
    store_id = created.data["target"]["id"]
    bad = await running.call(admin, "manage.create_store", {"name": "bad name!"})
    assert bad.error_code == "invalid_name"
    taken = await running.call(admin, "manage.create_store", {"name": "house-notes"})
    assert taken.ok is False

    renamed = await running.call(
        admin, "manage.update_store", {"store_id": store_id, "name": "notes"}
    )
    assert renamed.ok, renamed.error
    store = await running.knowledge.service().store(store_id)
    assert store["name"] == "notes"

    path = {"store_id": store_id, "path": "rooms/hall.md"}
    first = await running.call(
        admin, "manage.write_file", {**path, "content": "# Hall\nOne lamp.\n"}
    )
    assert first.ok, first.error
    exists = await running.call(admin, "manage.write_file", {**path, "content": "x"})
    assert exists.error_code == "file_exists"
    second = await running.call(
        admin,
        "manage.write_file",
        {**path, "content": "# Hall\nTwo lamps.\n", "base_version": 1},
    )
    assert second.ok, second.error
    conflict = await running.call(
        admin,
        "manage.write_file",
        {**path, "content": "# Hall\n", "base_version": 1},
    )
    assert conflict.error_code == "version_conflict"
    state = await running.knowledge.service().file_state(store_id, "rooms/hall.md")
    assert state is not None
    assert state["content"] == "# Hall\nTwo lamps.\n"
    history = await running.knowledge.service().history(store_id, "rooms/hall.md")
    assert {h.get("author_agent_id") for h in history} == {admin.id}
    rows = await running.changes()
    assert [r["action"] for r in rows] == [
        "store.create",
        "store.update",
        "file.create",
        "file.write",
    ]
    assert rows[-1]["target_path"] == "rooms/hall.md"
    assert rows[-1]["target_version"] == state["version"]


# ------------------------------------------------------------- settings


async def test_change_settings(running: Running) -> None:
    admin = await running.admin()
    result = await running.call(
        admin,
        "manage.change_settings",
        {"changes": {"pipeline.agent_daily_budget_usd": 3}},
    )
    assert result.ok, result.error
    service = running.settings.service()
    assert service.stored("pipeline.agent_daily_budget_usd") == 3
    [entry] = await service.history(1)
    assert entry.actor.kind == "agent"
    assert entry.actor.id == admin.id
    [row] = await running.changes()
    assert row["target_kind"] == "settings"
    assert row["settings_entry_id"] == entry.id

    invalid = await running.call(
        admin,
        "manage.change_settings",
        {"changes": {"pipeline.agent_daily_budget_usd": -1}},
    )
    assert invalid.error_code == "settings_invalid"
    # API keys are not settings.
    key = await running.call(
        admin, "manage.change_settings", {"changes": {"keys": {"openai": "sk-x"}}}
    )
    assert key.error_code == "settings_invalid"
    same = await running.call(
        admin,
        "manage.change_settings",
        {"changes": {"pipeline.agent_daily_budget_usd": 3}},
    )
    assert same.error_code == "no_change"


# ----------------------------------------------------------- the record


async def test_a_failed_record_does_not_hide_the_change(
    running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = await running.admin()
    other = await running.agent(name="Other")
    real_run = running.db.run

    async def fail_on_record(fn: Any) -> Any:
        code = getattr(fn, "__code__", None)
        if code is not None and any("manage_changes" in str(c) for c in code.co_consts):
            msg = "disk full"
            raise sqlite3.OperationalError(msg)
        return await real_run(fn)

    monkeypatch.setattr(running.db, "run", fail_on_record)
    result = await running.call(
        admin, "manage.set_agent_enabled", {"agent_id": other.id, "enabled": False}
    )
    monkeypatch.undo()
    assert result.ok, result.error
    assert result.data["change_id"] is None
    assert (await running.agents.get(other.id)).enabled is False
    assert await running.changes() == []


async def test_redacted_text_is_refused(running: Running) -> None:
    admin = await running.admin()
    other = await running.agent(name="Other")
    result = await running.call(
        admin,
        "manage.update_agent",
        {
            "agent_id": other.id,
            "base_version": 1,
            "changes": {"instructions": "Use the key [redacted]."},
        },
    )
    assert result.error_code == "clipped_text"


def test_plan_is_frozen() -> None:
    plan = ChangePlan(
        action="agent.update",
        target_kind="agent",
        target_id="x",
        payload_json='{"a": 1}',
        base_json="{}",
        diff_json='{"changes": []}',
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        plan.payload_json = "{}"  # type: ignore[misc]
    copy = plan.payload
    copy["a"] = 2
    assert plan.payload == {"a": 1}


def _one_wins(first: ToolResult, second: ToolResult, code: str) -> ToolResult:
    """Exactly one call ran. The other got ``code``. Return the winner."""
    results = [first, second]
    winners = [r for r in results if r.ok]
    losers = [r for r in results if not r.ok]
    assert len(winners) == 1, [(r.ok, r.error_code, r.error) for r in results]
    assert losers[0].error_code == code, losers[0].error
    return winners[0]


async def test_parallel_changes_to_one_target_do_not_both_run(
    running: Running,
) -> None:
    """Parallel tool calls of one turn: the base check and the write are one
    step, so the second change sees the first and fails (review M1)."""
    admin = await running.admin()
    other = await running.agent(name="Other", tools__self=True)
    created = await running.call(
        admin,
        "manage.create_agent_item",
        {"agent_id": other.id, "kind": "rule", "spec": RULE},
    )
    rule_id = created.data["target"]["id"]

    def update_rule(match: str) -> Any:
        return running.call(
            admin,
            "manage.update_agent_item",
            {
                "agent_id": other.id,
                "kind": "rule",
                "item_id": rule_id,
                "spec": {**RULE, "match": match},
            },
        )

    _one_wins(
        *(await asyncio.gather(update_rule("{{ 1 }}"), update_rule("{{ 2 }}"))),
        "version_conflict",
    )
    [rule] = await running.scheduler.state_store.list_items(other.id, "rule")
    assert rule["latest_version"] == 2

    schedule = await running.call(
        admin,
        "manage.create_agent_item",
        {
            "agent_id": other.id,
            "kind": "trigger",
            "spec": {"type": "time", "cron": "0 6 * * *"},
        },
    )
    item_id = schedule.data["target"]["id"]

    def update_schedule(cron: str) -> Any:
        return running.call(
            admin,
            "manage.update_agent_item",
            {
                "agent_id": other.id,
                "kind": "trigger",
                "item_id": item_id,
                "spec": {"type": "time", "cron": cron},
            },
        )

    _one_wins(
        *(
            await asyncio.gather(
                update_schedule("0 7 * * *"), update_schedule("0 8 * * *")
            )
        ),
        "version_conflict",
    )

    def budget(value: int) -> Any:
        return running.call(
            admin,
            "manage.change_settings",
            {"changes": {"pipeline.agent_daily_budget_usd": value}},
        )

    winner = _one_wins(
        *(await asyncio.gather(budget(3), budget(7))), "version_conflict"
    )
    stored = running.settings.service().stored("pipeline.agent_daily_budget_usd")
    assert winner.data["result"] == {"changed": ["pipeline.agent_daily_budget_usd"]}
    assert stored in {3, 7}
    [row] = [r for r in await running.changes() if r["target_kind"] == "settings"]
    [entry] = await running.settings.service().history(1)
    assert row["settings_entry_id"] == entry.id

    store = await running.call(admin, "manage.create_store", {"name": "notes"})
    store_id = store.data["target"]["id"]

    def describe(text: str) -> Any:
        return running.call(
            admin, "manage.update_store", {"store_id": store_id, "description": text}
        )

    _one_wins(*(await asyncio.gather(describe("A"), describe("B"))), "version_conflict")

    def enabled(value: bool) -> Any:
        return running.call(
            admin, "manage.set_agent_enabled", {"agent_id": other.id, "enabled": value}
        )

    # Both plans see the agent on. The second disable must not run.
    _one_wins(
        *(await asyncio.gather(enabled(False), enabled(False))), "version_conflict"
    )
    assert (await running.agents.get(other.id)).enabled is False
    # A copy and a delete made from the same version: one of them fails.
    copy, delete = await asyncio.gather(
        running.call(admin, "manage.copy_agent", {"agent_id": other.id}),
        running.call(
            admin,
            "manage.update_agent",
            {"agent_id": other.id, "base_version": 1, "changes": {"name": "Moved"}},
        ),
    )
    assert copy.ok or delete.ok
    assert {r.error_code for r in (copy, delete) if not r.ok} <= {"version_conflict"}


def test_unified_lines_keep_an_added_line_apart() -> None:
    """A last line without a line break never joins the added line (L1)."""
    lines = unified_lines("a\nb", "a\nb plus unlock")
    assert lines[-2:] == ["-b", "+b plus unlock"]
    assert not any("\n" in line for line in lines)
    long_old = "x" * 300
    long_new = "x" * 300 + " plus unlock"
    change = _change("instructions", long_old, long_new)
    assert change["unified"][-2:] == [f"-{long_old}", f"+{long_new}"]
    # A change of the final line break alone is visible.
    assert unified_lines("a\nb", "a\nb\n")[-1] == "\\ No newline at end of the old text"


def test_diff_paths_are_unambiguous() -> None:
    """A key with a dot makes its mapping one value (L2)."""
    old = {"spec": {"x": {"y": 5}}}
    new = {"spec": {"x.y": 99, "x": {"y": 5}}}
    changes = field_changes(old, new)
    assert changes != []
    assert {"path": "spec", "old": None, "new": new["spec"]} in changes


async def test_create_agent_diff_shows_each_schema_key(running: Running) -> None:
    admin = await running.admin()
    schema = {
        "type": "object",
        "properties.ok": {"type": "string", "description": "HIDDEN"},
        "properties": {"ok": {"type": "boolean"}},
    }
    result = await running.call(
        admin,
        "manage.create_agent",
        {
            "definition": {
                "name": "Schema",
                "result": {"type": "structured", "schema": schema},
            }
        },
        dry_run=True,
    )
    assert result.ok, result.error
    assert result.data is not None
    changes = result.data["diff"]["changes"]
    [row] = [c for c in changes if c["path"].startswith("result.schema")]
    assert row == {"path": "result.schema", "old": None, "new": schema}
    assert await running.changes() == []


# ------------------------------------------- review L3: secrets in reads


async def test_reads_redact_the_ha_token_and_a_shadowed_key(
    running: Running, fake_ha: FakeHA
) -> None:
    admin = await running.admin()
    # The stored key shadows the fallback key of the options.
    await running.settings.service().set_key("openai", STORED_KEY)
    assert running.settings.keys.key("openai").reveal() == STORED_KEY  # type: ignore[union-attr]
    knowledge = running.knowledge.service()
    store = await knowledge.create_store("notes", "", None, kind="pipeline")
    text = f"token: {fake_ha.token}\nold key: {FALLBACK_KEY}\nkey: {STORED_KEY}\n"
    await knowledge.put_file(store["id"], "secrets.md", text, None)
    for tool, args in (
        ("manage.read_text", {"store_id": store["id"], "path": "secrets.md"}),
        ("manage.read_item", {"store_id": store["id"], "path": "secrets.md"}),
    ):
        result = await running.call(admin, tool, args)
        assert result.ok, result.error
        dumped = json.dumps(result.data)
        for secret in (fake_ha.token, FALLBACK_KEY, STORED_KEY):
            assert secret not in dumped, (tool, secret)
        assert "[redacted]" in dumped
    # Inspect uses the same list.
    values = running.settings.secret_values()
    assert {fake_ha.token, FALLBACK_KEY, STORED_KEY} <= set(values)


# --------------------------------------------- the backstop settings


async def test_agent_cannot_change_the_backstop_settings(running: Running) -> None:
    """TASK-109: the installation budget, the sandbox limits and the
    allowed models stay with the operator. The tool refuses in the plan
    step, and the settings service refuses an agent actor.
    A person and the app can still change them."""
    admin = await running.admin()
    service = running.settings.service()
    changes: dict[str, Any] = {
        "pipeline.daily_budget_usd": 100.0,
        "code.daily_budget_usd": 100.0,
        "pipeline.sandbox_limits": None,
        "code.allowed_models": ["openai/*"],
        # TASK-186: the low credit warning stays with the operator.
        "low_credit_threshold_usd": 0.0,
        # TASK-223: an agent must not rate the models that it chooses from.
        "model_labels": {"openai:gpt-6-luna": {"tier": "heavy"}},
    }
    before = running.settings.low_credit_threshold_usd()
    for name, value in changes.items():
        result = await running.call(
            admin, "manage.change_settings", {"changes": {name: value}}
        )
        assert result.error_code == "operator_only_setting", name
        with pytest.raises(SettingsPersonOnlyError):
            await service.update({name: value}, Actor("agent", admin.id))
    assert await running.changes() == []
    assert running.settings.low_credit_threshold_usd() == before
    with pytest.raises(SettingsPersonOnlyError):
        await service.reset(["code.allowed_models"], actor=Actor("agent", admin.id))
    await service.update({"code.allowed_models": ["openai/*"]}, Actor("person", "p"))
    assert running.settings.harness("code").allowed_models() == ("openai/*",)
