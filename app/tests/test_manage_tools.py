"""The ``manage`` tool group (task-31.1) in the running app.

The tests start the app with ``default_components`` and FakeHA, and call
each manage tool through the wired executor. They prove:

- each tool returns the data of the management API service code;
- an agent without the group never reaches the reader (out-of-scope test);
- no result holds an API key value, the link secret or an approval action
  ID, also when the value is in a knowledge file or an invocation;
- each result stays below the size limit;
- the audit log records each call;
- the reader has read methods only and holds no definition writer.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args

import pytest
from hagent_app.agents import Agent, AgentReader, AgentsComponent, AgentService
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import App, default_components
from hagent_app.backtest import store as backtest_store
from hagent_app.config import Config
from hagent_app.knowledge import KnowledgeComponent
from hagent_app.link import LinkComponent
from hagent_app.manage import ManageComponent
from hagent_app.settings import SettingsComponent
from hagent_app.storage import Database
from hagent_app.tools import ToolContext, ToolResult, ToolsComponent
from hagent_app.tools.manage import (
    MANAGE_TOOLS,
    MAX_RESULT_CHARS,
    ManageReader,
    fit,
    page,
    page_more,
)
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.home import populate
from helpers.tools import Harness, harness
from pydantic import ValidationError

KEY = "sk-test-" + "k" * 40
OTHER_KEY = "or-test-" + "q" * 40
UNKNOWN = "0" * 32


@dataclass
class Running:
    app: App
    db: Database
    tools: ToolsComponent
    agents: AgentService
    settings: SettingsComponent
    knowledge: KnowledgeComponent
    manage: ManageComponent

    async def agent(self, **changes: Any) -> Agent:
        changes.setdefault("name", f"Agent {len(await self.agents.list_agents())}")
        data = definition(**changes)
        return await self.agents.create(AgentDefinition.from_json(json.dumps(data)))

    async def call(
        self, agent: Agent, tool: str, args: dict[str, Any] | None = None
    ) -> ToolResult:
        ctx = ToolContext(agent, invocation_id=None)
        return await self.tools.executor().execute(ctx, tool, args or {})


def _component[T](components: list[Any], cls: type[T]) -> T:
    return next(c for c in components if isinstance(c, cls))


@pytest.fixture
async def running(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Running]:
    populate(fake_ha)
    config = Config(
        ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path, port=0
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
            _component(components, ManageComponent),
        )
    finally:
        await app.stop()


# ------------------------------------------------------- the definition


def test_group_is_off_by_default() -> None:
    data = definition()
    assert AgentDefinition.from_json(json.dumps(data)).tools.manage is False


def test_stored_definition_without_the_field_reads_as_off() -> None:
    data = definition()
    data["tools"] = {"self": False, "knowledge": True, "memory": True}
    parsed = AgentDefinition.from_json(json.dumps(data))
    assert parsed.tools.manage is False
    assert parsed.tools.enabled("manage") is False


@pytest.mark.parametrize("ref", ["manage", "manage.*", "manage.get_agent"])
def test_approval_accepts_manage_refs(ref: str) -> None:
    data = definition(tools__manage=True, approval={"tools": [ref]})
    parsed = AgentDefinition.from_json(json.dumps(data))
    assert parsed.approval.tools == (ref,)


def test_approval_refuses_manage_refs_when_the_group_is_off() -> None:
    data = definition(approval={"tools": ["manage.*"]})
    with pytest.raises(ValidationError, match="'manage' is off"):
        AgentDefinition.from_json(json.dumps(data))


# ------------------------------------------------------------- scope


async def test_agent_without_the_group_never_reads_the_data(
    running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[str] = []
    for name in dir(ManageComponent):
        if name.startswith("_") or name in {"start", "stop", "name", "redact"}:
            continue

        def spy(*_args: Any, _name: str = name, **_kw: Any) -> Any:
            reads.append(_name)
            raise AssertionError(_name)

        monkeypatch.setattr(running.manage, name, spy)
    agent = await running.agent()
    for tool in MANAGE_TOOLS:
        result = await running.call(agent, tool.name, {})
        assert result.error_code == "tool_off", tool.name
    assert reads == []
    entries = await running.tools.audit.entries(agent.id, limit=200)  # type: ignore[union-attr]
    assert {e.tool for e in entries} == {t.name for t in MANAGE_TOOLS}
    assert {e.decision for e in entries} == {"denied"}


async def test_spec_lists_manage_tools_only_with_the_group(running: Running) -> None:
    executor = running.tools.executor()
    off = await running.agent()
    on = await running.agent(tools__manage=True)
    names_off = {s.name for s in executor.tools_for(off.definition)}
    names_on = {s.name for s in executor.tools_for(on.definition)}
    manage = {t.name for t in MANAGE_TOOLS}
    assert not names_off & manage
    assert names_on >= manage


READ_METHODS = {
    "redact",
    "list_agents",
    "get_agent",
    "list_versions",
    "get_version",
    "diff_versions",
    "list_rules",
    "get_rule",
    "list_backtests",
    "get_backtest",
    "list_trials",
    "schedules",
    "list_invocations",
    "trace",
    "search_history",
    "read_turn",
    "list_stores",
    "list_items",
    "read_item",
    "search_knowledge",
    "audit",
    "list_approvals",
    "get_approval",
    "cost",
    "settings",
    "ha_catalog",
    "definition_text",
    "file_text",
}


def test_reader_protocol_has_only_read_methods() -> None:
    public = {n for n in dir(ManageReader) if not n.startswith("_")}
    assert public == READ_METHODS


async def test_manage_reader_holds_no_definition_writer(running: Running) -> None:
    """The reader holds no writer and no component that owns one.

    A walk of the whole object graph proves little here: in the running
    app, the registry listeners and the call observer link every component
    to every other one. The tools call the reader only through
    ``ManageReader``, which has read methods only.
    """
    assert running.tools.executor().env.manage is running.manage
    forbidden = (AgentService, AgentsComponent, LinkComponent, ToolsComponent)
    held = vars(running.manage).values()
    assert not [v for v in held if isinstance(v, forbidden)]
    assert any(isinstance(v, AgentReader) for v in held)


# ------------------------------------------------------------- tools


async def _setup(running: Running) -> tuple[Agent, Agent]:
    admin = await running.agent(name="Admin", tools__manage=True)
    other = await running.agent(name="Other", instructions="Keep the hall lit.")
    changed = other.definition.to_data()
    changed["instructions"] = "Keep the hall lit at night."
    await running.agents.update(
        other.id, AgentDefinition.from_json(json.dumps(changed))
    )
    await running.settings.service().set_key("openai", KEY)
    return admin, other


async def test_agent_tools(running: Running) -> None:
    admin, other = await _setup(running)
    result = await running.call(admin, "manage.list_agents")
    assert result.ok, result.error
    names = {a["name"] for a in result.data["items"]}
    # "Admin agent" is the built-in admin agent (task-31.3).
    assert names == {"Admin", "Admin agent", "Other"}
    assert "definition" not in result.data["items"][0]

    result = await running.call(admin, "manage.get_agent", {"agent_id": other.id})
    assert result.ok, result.error
    assert result.data["definition"]["instructions"] == "Keep the hall lit at night."
    assert result.data["prompts"]["review_prompt"]["level"] == "default"

    result = await running.call(admin, "manage.list_versions", {"agent_id": other.id})
    assert [v["version"] for v in result.data["items"]] == [2, 1]

    result = await running.call(
        admin, "manage.get_version", {"agent_id": other.id, "version": 1}
    )
    assert result.data["definition"]["instructions"] == "Keep the hall lit."

    result = await running.call(
        admin,
        "manage.diff_versions",
        {"agent_id": other.id, "from_version": 1, "to_version": 2},
    )
    assert result.data["changes"] == [
        {
            "path": "instructions",
            "old": "Keep the hall lit.",
            "new": "Keep the hall lit at night.",
        }
    ]


async def test_unknown_items_give_error_codes(running: Running) -> None:
    admin, other = await _setup(running)
    cases: list[tuple[str, dict[str, Any], str]] = [
        ("manage.get_agent", {"agent_id": UNKNOWN}, "agent_not_found"),
        ("manage.list_versions", {"agent_id": UNKNOWN}, "agent_not_found"),
        (
            "manage.get_version",
            {"agent_id": other.id, "version": 9},
            "version_not_found",
        ),
        ("manage.list_rules", {"agent_id": UNKNOWN}, "agent_not_found"),
        (
            "manage.get_rule",
            {"agent_id": other.id, "rule_id": UNKNOWN},
            "rule_not_found",
        ),
        (
            "manage.get_backtest",
            {"agent_id": other.id, "backtest_id": UNKNOWN},
            "backtest_not_found",
        ),
        ("manage.get_trace", {"invocation_id": UNKNOWN}, "invocation_not_found"),
        (
            "manage.read_turn",
            {"agent_id": other.id, "turn_id": UNKNOWN},
            "turn_not_found",
        ),
        ("manage.get_approval", {"request_id": UNKNOWN}, "approval_not_found"),
        (
            "manage.search_history",
            {"agent_id": UNKNOWN, "query": "x"},
            "agent_not_found",
        ),
    ]
    for tool, args, code in cases:
        result = await running.call(admin, tool, args)
        assert not result.ok, tool
        assert result.error_code == code, (tool, result.error)


async def test_inspect_and_rule_tools_return_lists(running: Running) -> None:
    admin, other = await _setup(running)
    calls: list[tuple[str, dict[str, Any]]] = [
        ("manage.list_rules", {"agent_id": other.id}),
        ("manage.list_backtests", {"agent_id": other.id, "rule_id": UNKNOWN}),
        ("manage.list_trials", {"agent_id": other.id, "rule_id": UNKNOWN}),
        ("manage.list_stores", {}),
        ("manage.search_history", {"agent_id": other.id, "query": "hall"}),
    ]
    for tool, args in calls:
        result = await running.call(admin, tool, args)
        assert result.ok, (tool, result.error)
        assert isinstance(result.data["items"], list), tool
        assert "total" in result.data
    for tool, args in (
        ("manage.list_invocations", {"agent_id": other.id}),
        ("manage.list_approvals", {"status": "pending"}),
    ):
        result = await running.call(admin, tool, args)
        assert result.ok, (tool, result.error)
        assert result.data == {"items": []}, tool
    result = await running.call(admin, "manage.list_schedules", {})
    assert result.ok, result.error
    assert set(result.data) >= {"items", "runs", "events"}
    result = await running.call(admin, "manage.cost_report", {"days": 7})
    assert result.ok, result.error
    assert result.data["days"] == 7
    assert "by_agent" in result.data


async def test_audit_log_records_each_manage_call(running: Running) -> None:
    admin, _ = await _setup(running)
    await running.call(admin, "manage.list_agents")
    await running.call(admin, "manage.read_settings")
    result = await running.call(admin, "manage.read_audit", {"agent_id": admin.id})
    assert result.ok, result.error
    rows = result.data["items"]
    # The audit read itself is in the log before it runs.
    assert [r["tool"] for r in rows] == [
        "manage.read_audit",
        "manage.read_settings",
        "manage.list_agents",
    ]
    assert rows[1]["decision"] == "allowed"
    assert rows[1]["status"] == "ok"
    assert rows[2]["level"] == "manage"


async def test_settings_show_only_the_masked_key(running: Running) -> None:
    admin, _ = await _setup(running)
    result = await running.call(admin, "manage.read_settings")
    assert result.ok, result.error
    key = result.data["keys"]["openai"]
    assert key["set"] is True
    assert key["hint"] == "…" + KEY[-4:]
    assert KEY not in json.dumps(result.data)


async def test_no_result_holds_a_secret(running: Running) -> None:
    admin, other = await _setup(running)
    assert other.private_store is not None
    store_id = other.private_store.id
    service = running.knowledge.running_service()
    assert service is not None
    await service.put_file(
        store_id, "notes.md", f"# Notes\n\nThe key is {KEY}.\n", None
    )
    action = "HAGENT_ACCEPT_" + "a" * 32
    await service.put_file(store_id, "action.md", f"Answer with {action}.\n", None)
    for path, secret in (("notes.md", KEY), ("action.md", action)):
        result = await running.call(
            admin, "manage.read_item", {"store_id": store_id, "path": path}
        )
        assert result.ok, result.error
        text = json.dumps(result.data)
        assert secret not in text
        assert "[redacted]" in text
    result = await running.call(admin, "manage.list_items", {"store_id": store_id})
    assert result.ok, result.error
    assert {i["path"] for i in result.data["items"]} >= {"notes.md", "action.md"}


async def test_redact_replaces_every_secret(running: Running) -> None:
    await running.settings.service().set_key("openai", KEY)
    link_secret = running.manage.secrets()[0]
    assert KEY in running.manage.secrets()
    data = {"a": [f"x {KEY} y", {"b": link_secret}], "c": "HAGENT_REJECT_" + "b" * 32}
    text = json.dumps(running.manage.redact(data))
    assert KEY not in text
    assert link_secret not in text
    assert "HAGENT_REJECT_" not in text


async def test_ha_catalog_filters(running: Running) -> None:
    admin, _ = await _setup(running)
    result = await running.call(
        admin, "manage.ha_catalog", {"kind": "entities", "domain": "light"}
    )
    assert result.ok, result.error
    ids = {e["entity_id"] for e in result.data["items"]}
    assert ids
    assert all(i.startswith("light.") for i in ids)
    result = await running.call(
        admin, "manage.ha_catalog", {"kind": "entities", "area_id": "kitchen"}
    )
    assert {e["area_id"] for e in result.data["items"]} == {"kitchen"}
    result = await running.call(admin, "manage.ha_catalog", {"kind": "areas"})
    assert {"kitchen"} <= {a["id"] for a in result.data["items"]}
    result = await running.call(
        admin, "manage.ha_catalog", {"kind": "services", "domain": "light"}
    )
    assert all(s.startswith("light.") for s in result.data["items"])
    result = await running.call(
        admin, "manage.ha_catalog", {"kind": "entities", "limit": 1}
    )
    assert len(result.data["items"]) == 1
    assert result.data["truncated"] is True


async def test_large_item_fits_the_size_limit(running: Running) -> None:
    admin, other = await _setup(running)
    assert other.private_store is not None
    service = running.knowledge.running_service()
    assert service is not None
    body = "\n\n".join(f"## Part {i}\n\n" + "word " * 400 for i in range(20))
    await service.put_file(other.private_store.id, "big.md", body, None)
    result = await running.call(
        admin,
        "manage.read_item",
        {"store_id": other.private_store.id, "path": "big.md"},
    )
    assert result.ok, result.error
    assert len(json.dumps(result.data, ensure_ascii=False)) <= MAX_RESULT_CHARS
    assert "[cut:" in json.dumps(result.data)


async def test_search_knowledge_uses_every_store(running: Running) -> None:
    admin, other = await _setup(running)
    assert other.private_store is not None
    service = running.knowledge.running_service()
    assert service is not None
    await service.put_file(
        other.private_store.id, "hall.md", "The hall lamp is warm white.\n", None
    )
    result = await running.call(admin, "manage.search_knowledge", {"query": "lamp"})
    assert result.ok, result.error
    assert isinstance(result.data["items"], list)


# ------------------------------------------------------------ size helpers


def test_page_marks_a_cut_list() -> None:
    assert page([{"a": 1}, {"a": 2}], 1) == {
        "items": [{"a": 1}],
        "total": 2,
        "truncated": True,
    }
    assert page([{"a": 1}], 5) == {"items": [{"a": 1}], "total": 1}


def test_page_more_has_no_total() -> None:
    assert page_more([{"a": 1}, {"a": 2}], 1) == {"items": [{"a": 1}], "more": True}
    assert page_more([{"a": 1}], 1) == {"items": [{"a": 1}]}


def test_fit_clips_text_then_cuts_lists() -> None:
    small = {"text": "x" * 3000}
    clipped = fit(small)
    assert clipped["text"].startswith("x" * 2000)
    assert "[cut: 1000 more characters]" in clipped["text"]
    many = {"items": [{"name": "n" * 100, "i": i} for i in range(1000)]}
    out = fit(many)
    assert len(json.dumps(out)) <= MAX_RESULT_CHARS
    assert out["truncated"] is True
    assert out["items"][0]["i"] == 0


# ------------------------------------------------- executor with a fake reader


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        yield value


async def test_manage_call_stops_when_the_audit_write_fails(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await h.agent(tools__manage=True)

    async def broken(*_args: Any, **_kw: Any) -> int:
        msg = "disk full"
        raise RuntimeError(msg)

    monkeypatch.setattr(h.audit, "begin", broken)
    result = await h.call(agent, "manage.list_agents", {})
    assert result.error_code == "audit_failed"
    assert h.manage.calls == []


async def test_manage_dry_run_reads_and_records(h: Harness) -> None:
    """A test invocation runs a read tool: it changes nothing."""
    agent = await h.agent(tools__manage=True)
    result = await h.call(agent, "manage.read_settings", {}, dry_run=True)
    assert result.ok, result.error
    assert h.manage.calls == [("manage.settings",)]
    [entry] = await h.audit.entries(agent.id)
    assert entry.tool == "manage.read_settings"
    assert entry.status == "ok"


async def test_manage_approval_ref_holds_the_call(h: Harness) -> None:
    agent = await h.agent(tools__manage=True, approval={"tools": ["manage.get_agent"]})
    result = await h.call(agent, "manage.get_agent", {"agent_id": UNKNOWN})
    # The harness has no approval gate.
    assert result.error_code == "approval_unavailable"
    assert h.manage.calls == []
    result = await h.call(agent, "manage.list_agents", {})
    assert result.ok, result.error


# ------------------------------------------------------------ seeded data


async def _sql(db: Database, statement: str, *args: Any) -> None:
    def run(conn: sqlite3.Connection) -> None:
        conn.execute(statement, args)

    await db.run(run)


async def _seed(running: Running, other: Agent) -> dict[str, str]:
    """A rule with a backtest and a trial, an invocation with a turn whose
    input and request hold the API key, and a pending approval request."""
    ctx = ToolContext(other, invocation_id=None)
    executor = running.tools.executor()
    created = await executor.execute(
        ctx,
        "self.create",
        {
            "kind": "rule",
            "spec": {
                "name": "probe",
                "match": "{{ true }}",
                "action": {"type": "template", "template": "on"},
            },
        },
    )
    assert created.ok, created.error
    rule_id = created.data["id"]
    ids = {
        "rule": rule_id,
        "backtest": "b" * 32,
        "invocation": "c" * 32,
        "turn": "d" * 32,
        "approval": "e" * 32,
    }
    now = datetime.now(UTC).isoformat()

    def backtest(conn: sqlite3.Connection) -> None:
        backtest_store.insert_backtest(
            conn,
            ids["backtest"],
            agent_id=other.id,
            rule_id=rule_id,
            version=1,
            agent_version=other.version,
            since=now,
            until=now,
            max_cases=None,
        )

    await running.db.run(backtest)
    await _sql(
        running.db,
        "INSERT INTO invocations (id, agent_id, queue_key, source, source_key,"
        " dry_run, request, created_at, started_at, finished_at, status, path,"
        " result, agent_version, turn_id, cost_pusd)"
        " VALUES (?, ?, ?, 'invoke', 'invoke', 0, ?, ?, ?, ?, 'ok', 'agent_turn',"
        " ?, ?, ?, 0)",
        ids["invocation"],
        other.id,
        other.id,
        json.dumps({"data": {"note": f"key {KEY}"}}),
        now,
        now,
        now,
        json.dumps("done"),
        other.version,
        ids["turn"],
    )
    await _sql(
        running.db,
        "INSERT INTO turns (id, agent_id, agent_version, invocation_id, source,"
        " source_key, dry_run, started_at, finished_at, status, input,"
        " instructions_sha256, prompt, result, messages, requests, tool_calls,"
        " input_tokens, cache_read_tokens, output_tokens) VALUES"
        " (?, ?, ?, ?, 'invoke', 'invoke', 0, ?, ?, 'ok', ?, 'x', 'prompt',"
        " ?, '[]', 1, 0, 10, 0, 5)",
        ids["turn"],
        other.id,
        other.version,
        ids["invocation"],
        now,
        now,
        json.dumps({"text": f"the hall key is {KEY}"}),
        json.dumps("done"),
    )
    await _sql(
        running.db,
        "INSERT INTO rule_trials (id, agent_id, rule_id, version, invocation_id,"
        " created_at, status, rule_result, agent_result, cost_pusd)"
        " VALUES (?, ?, ?, 1, ?, ?, 'agreed', '1', '1', 5)",
        "f" * 32,
        other.id,
        rule_id,
        ids["invocation"],
        now,
    )
    await _sql(
        running.db,
        "INSERT INTO approval_requests (id, created_at, expires_at, agent_id,"
        " agent_version, invocation_id, tool, summary, request, approvers, status)"
        " VALUES (?, ?, ?, ?, ?, ?, 'ha.call_service', 'Agent asks.', ?, '[]',"
        " 'pending')",
        ids["approval"],
        now,
        now,
        other.id,
        other.version,
        ids["invocation"],
        json.dumps({"domain": "light", "service": "turn_on"}),
    )
    return ids


async def test_detail_tools_read_seeded_data(running: Running) -> None:
    admin, other = await _setup(running)
    other = await running.agents.get(other.id)
    data = other.definition.to_data()
    data["tools"]["self"] = True
    other = await running.agents.update(
        other.id, AgentDefinition.from_json(json.dumps(data))
    )
    ids = await _seed(running, other)
    agent_id = other.id

    result = await running.call(
        admin, "manage.get_rule", {"agent_id": agent_id, "rule_id": ids["rule"]}
    )
    assert result.ok, result.error
    assert result.data["spec_version"] == 1
    assert result.data["spec"]["name"] == "probe"
    result = await running.call(
        admin,
        "manage.get_rule",
        {"agent_id": agent_id, "rule_id": ids["rule"], "version": 7},
    )
    assert result.error_code == "version_not_found"
    result = await running.call(admin, "manage.list_rules", {"agent_id": agent_id})
    assert [r["id"] for r in result.data["items"]] == [ids["rule"]]

    result = await running.call(
        admin,
        "manage.list_backtests",
        {"agent_id": agent_id, "rule_id": ids["rule"]},
    )
    assert [b["id"] for b in result.data["items"]] == [ids["backtest"]]
    result = await running.call(
        admin,
        "manage.get_backtest",
        {"agent_id": agent_id, "backtest_id": ids["backtest"]},
    )
    assert result.ok, result.error
    assert result.data["rule_id"] == ids["rule"]
    result = await running.call(
        admin, "manage.list_trials", {"agent_id": agent_id, "rule_id": ids["rule"]}
    )
    assert [t["status"] for t in result.data["items"]] == ["agreed"]

    # Another agent's ID never reads this agent's backtest.
    result = await running.call(
        admin,
        "manage.get_backtest",
        {"agent_id": admin.id, "backtest_id": ids["backtest"]},
    )
    assert result.error_code == "backtest_not_found"

    result = await running.call(
        admin, "manage.get_trace", {"invocation_id": ids["invocation"]}
    )
    assert result.ok, result.error
    assert result.data["invocation"]["id"] == ids["invocation"]
    result = await running.call(
        admin, "manage.read_turn", {"agent_id": agent_id, "turn_id": ids["turn"]}
    )
    assert result.ok, result.error
    assert result.data["turn_id"] == ids["turn"]
    # The turn belongs to another agent than the one named.
    result = await running.call(
        admin, "manage.read_turn", {"agent_id": admin.id, "turn_id": ids["turn"]}
    )
    assert result.error_code == "turn_not_found"

    result = await running.call(
        admin, "manage.get_approval", {"request_id": ids["approval"]}
    )
    assert result.ok, result.error
    assert result.data["status"] == "pending"
    assert result.data["answers"] == []
    result = await running.call(admin, "manage.list_approvals", {})
    assert [a["id"] for a in result.data["items"]] == [ids["approval"]]


async def test_history_and_trace_never_show_a_key(running: Running) -> None:
    admin, other = await _setup(running)
    data = other.definition.to_data()
    data["tools"]["self"] = True
    other = await running.agents.update(
        other.id, AgentDefinition.from_json(json.dumps(data))
    )
    ids = await _seed(running, other)
    calls: list[tuple[str, dict[str, Any]]] = [
        ("manage.get_trace", {"invocation_id": ids["invocation"]}),
        ("manage.read_turn", {"agent_id": other.id, "turn_id": ids["turn"]}),
        ("manage.list_invocations", {"agent_id": other.id}),
        ("manage.list_invocations", {"query": "hall"}),
        ("manage.search_history", {"agent_id": other.id, "query": "hall"}),
    ]
    for tool, args in calls:
        result = await running.call(admin, tool, args)
        assert result.ok, (tool, result.error)
        assert KEY not in json.dumps(result.data), tool
    result = await running.call(
        admin, "manage.get_trace", {"invocation_id": ids["invocation"]}
    )
    assert "[redacted]" in json.dumps(result.data)


async def test_history_search_charges_the_searching_agent(
    running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin, other = await _setup(running)
    history = running.knowledge.history
    assert history is not None
    index = history._index
    charged: list[str | None] = []
    original = index.search

    async def spy(*args: Any, charge_agent_id: str | None = None, **kw: Any) -> Any:
        charged.append(charge_agent_id)
        return await original(*args, charge_agent_id=charge_agent_id, **kw)

    monkeypatch.setattr(index, "search", spy)
    result = await running.call(
        admin, "manage.search_history", {"agent_id": other.id, "query": "hall"}
    )
    assert result.ok, result.error
    assert charged == [admin.id]


def test_choices_match_the_api_constants() -> None:
    from hagent_app.approvals.api import STATUSES  # noqa: PLC0415
    from hagent_app.inspection.api import INVOCATION_STATUSES, PATHS  # noqa: PLC0415
    from hagent_app.tools.manage import ApprovalsArgs, InvocationsArgs  # noqa: PLC0415

    def choices(model: Any, name: str) -> set[str]:
        annotation = model.model_fields[name].annotation
        (literal, _none) = get_args(annotation)
        return set(get_args(literal))

    assert choices(InvocationsArgs, "status") == INVOCATION_STATUSES
    assert choices(InvocationsArgs, "path") == PATHS
    assert choices(ApprovalsArgs, "status") == STATUSES


async def test_manage_redacts_the_same_secrets_as_inspect(running: Running) -> None:
    from hagent_app.inspection import InspectComponent  # noqa: PLC0415

    await running.settings.service().set_key("openai", KEY)
    await running.settings.service().set_key("openrouter", OTHER_KEY)
    inspect = next(
        c for c in running.app._components if isinstance(c, InspectComponent)
    )
    assert set(running.manage.secrets()) == set(inspect.secrets())
