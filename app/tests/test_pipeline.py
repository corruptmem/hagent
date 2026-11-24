"""The agent-owned pipeline: versions, history, diff and rollback (task-51.1).

The tests start the app with ``default_components`` and FakeHA, and use the
``self`` tools and the management API (through a test client on the
pipeline routes). They prove:

- each change of a rule handler records a pipeline version, with a reason
  and an author, in the same transaction;
- the history, the diff and the rollback work through the tools and the
  API; a rollback restores the order, the rule versions, the states and
  the settings, and is itself a new version;
- the pipeline settings accept only a model in the allowlist of the core;
- the rule states and the gates (draft, backtest, shadow, active) stay.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent, AgentsComponent, AgentService
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import App, default_components
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.pipeline.component import PipelineComponent
from hagent_app.router import InvocationRequest, RouterComponent
from hagent_app.router import store as router_store
from hagent_app.tools import ToolContext, ToolResult, ToolsComponent
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.home import populate

DECISION = {"provider": "openai", "model": "gpt-6-luna"}


def _rule(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "match": "{{ source == 'invoke' }}",
        "action": {"type": "template", "template": name},
    }


@dataclass
class Env:
    tools: ToolsComponent
    agents: AgentService
    client: TestClient[Any, Any]
    db: Any
    router: RouterComponent

    async def agent(self, **changes: Any) -> Agent:
        changes.setdefault("tools__self", True)
        data = definition(**changes)
        return await self.agents.create(AgentDefinition.from_json(json.dumps(data)))

    async def call(self, agent: Agent, tool: str, args: dict[str, Any]) -> ToolResult:
        current = await self.agents.get(agent.id)
        ctx = ToolContext(current, invocation_id="inv-1")
        return await self.tools.executor().execute(ctx, tool, args)

    async def ok(self, agent: Agent, tool: str, args: dict[str, Any]) -> Any:
        result = await self.call(agent, tool, args)
        assert result.ok, (tool, result.error_code, result.error)
        return result.data

    async def rules(self, agent: Agent) -> list[tuple[str, int, str, bool]]:
        def run(conn: Any) -> list[tuple[str, int, str, bool]]:
            rows = conn.execute(
                "SELECT id, current_version, state, deleted_at IS NOT NULL"
                " FROM rules WHERE agent_id = ? ORDER BY deleted_at IS NOT NULL,"
                " position",
                (agent.id,),
            ).fetchall()
            return [(r[0], int(r[1]), r[2], bool(r[3])) for r in rows]

        found: list[tuple[str, int, str, bool]] = await self.db.run(run)
        return found

    async def api(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        resp = await self.client.request(method, path, json=body)
        return resp.status, await resp.json()


def _component[T](components: list[Any], cls: type[T]) -> T:
    return next(c for c in components if isinstance(c, cls))


@pytest.fixture
async def env(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Env]:
    populate(fake_ha)
    config = Config(
        ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path, port=0
    )
    components = default_components()
    app = App(config, components)
    ctx = await app.start()
    pipeline = _component(components, PipelineComponent)
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(pipeline.routes())
    try:
        async with TestClient(TestServer(http.make_app())) as client:
            yield Env(
                _component(components, ToolsComponent),
                _component(components, AgentsComponent).service(),
                client,
                ctx.db,
                _component(components, RouterComponent),
            )
    finally:
        await app.stop()


async def test_each_rule_change_records_a_version_with_reason_and_author(
    env: Env,
) -> None:
    agent = await env.agent()
    first = await env.ok(agent, "self.create", {"kind": "rule", "spec": _rule("a")})
    second = await env.ok(agent, "self.create", {"kind": "rule", "spec": _rule("b")})
    a, b = str(first["id"]), str(second["id"])
    await env.ok(
        agent, "self.update", {"kind": "rule", "item_id": a, "spec": _rule("a2")}
    )
    await env.ok(agent, "self.set_rule_state", {"rule_id": a, "state": "shadow"})
    await env.ok(agent, "self.reorder_rules", {"rule_ids": [b, a]})
    # A change that changes nothing adds no version.
    await env.ok(agent, "self.reorder_rules", {"rule_ids": [b, a]})
    # Another agent with the manage group changes a rule: it is the author.
    admin = await env.agent(name="Admin", tools__manage=True, tools__self=False)
    await env.ok(
        admin,
        "manage.set_agent_item_enabled",
        {"agent_id": agent.id, "kind": "rule", "item_id": b, "rule_state": "shadow"},
    )
    history = (await env.ok(agent, "self.pipeline_history", {}))["versions"]
    assert [v["version"] for v in history] == [6, 5, 4, 3, 2, 1]
    assert [v["reason"] for v in reversed(history)] == [
        f"rule {a}: created",
        f"rule {b}: created",
        f"rule {a}: new version 2",
        f"rule {a}: draft -> shadow",
        "handlers reordered",
        f"rule {b}: draft -> shadow",
    ]
    assert [v["author"] for v in history] == [f"agent:{admin.id}"] + ["agent"] * 5
    current = await env.ok(agent, "self.get_pipeline", {})
    assert current["version"] == 6
    assert current["config"]["handlers"] == [
        {"type": "rule", "rule_id": b, "version": 1, "state": "shadow"},
        {"type": "rule", "rule_id": a, "version": 2, "state": "shadow"},
    ]
    # The live scheduler items and the wake-up come with it, not versioned.
    assert current["schedules"] == []
    assert current["subscriptions"] == []
    assert current["wake_up"]["min_interval_seconds"] is None
    # The agent snapshot of the next invocation holds the new version.
    snapshot = await env.agents.get(agent.id)
    assert snapshot.pipeline_version == 6


async def test_diff_and_rollback_through_the_tools(env: Env) -> None:
    agent = await env.agent()
    a = str(
        (await env.ok(agent, "self.create", {"kind": "rule", "spec": _rule("a")}))["id"]
    )
    await env.ok(agent, "self.set_rule_state", {"rule_id": a, "state": "shadow"})
    # Version 2: rule a v1 in shadow. Then a new version, a new rule, a new
    # order, and a deleted rule.
    await env.ok(
        agent, "self.update", {"kind": "rule", "item_id": a, "spec": _rule("a2")}
    )
    b = str(
        (await env.ok(agent, "self.create", {"kind": "rule", "spec": _rule("b")}))["id"]
    )
    diff = await env.ok(agent, "self.diff_pipeline", {"from_version": 2})
    assert diff["to"] == 4
    handlers = diff["diff"]["handlers"]
    assert [h["rule_id"] for h in handlers["added"]] == [b]
    assert handlers["removed"] == []
    assert handlers["changed"] == [
        {
            "id": a,
            "from": {"type": "rule", "rule_id": a, "version": 1, "state": "shadow"},
            "to": {"type": "rule", "rule_id": a, "version": 2, "state": "draft"},
        }
    ]
    assert diff["diff"]["settings"] is None

    rolled = await env.ok(
        agent, "self.rollback_pipeline", {"version": 2, "reason": "b answered wrong"}
    )
    assert rolled["changed"] is True
    assert rolled["version"] == 5
    # Rule a is back at version 1 in shadow; rule b, which version 2 did not
    # have, is deleted. Its versions stay.
    assert await env.rules(agent) == [(a, 1, "shadow", False), (b, 1, "off", True)]
    history = (await env.ok(agent, "self.pipeline_history", {}))["versions"]
    assert history[0]["reason"] == "rollback to version 2: b answered wrong"
    # A rollback to the version before it brings rule b back.
    await env.ok(agent, "self.rollback_pipeline", {"version": 4, "reason": "undo"})
    assert await env.rules(agent) == [(a, 2, "draft", False), (b, 1, "draft", False)]
    # A rollback to the current content adds no version.
    again = await env.ok(agent, "self.rollback_pipeline", {"version": 6, "reason": "x"})
    assert again["changed"] is False
    unknown = await env.call(
        agent, "self.rollback_pipeline", {"version": 99, "reason": "x"}
    )
    assert unknown.error_code == "unknown_version"


async def test_rule_handlers_keep_their_states(env: Env) -> None:
    """Each rule state (draft, shadow, active, off) is a handler state."""
    agent = await env.agent()
    a = str(
        (await env.ok(agent, "self.create", {"kind": "rule", "spec": _rule("a")}))["id"]
    )
    states = []
    for state in ("shadow", "active", "off"):
        await env.ok(agent, "self.set_rule_state", {"rule_id": a, "state": state})
    for version in (1, 2, 3, 4):
        found = await env.api(
            "GET", f"/api/agents/{agent.id}/pipeline/versions/{version}"
        )
        states.append(found[1]["config"]["handlers"][0]["state"])
    assert states == ["draft", "shadow", "active", "off"]


async def test_pipeline_settings_take_only_an_allowed_model(env: Env) -> None:
    agent = await env.agent(guardrails__models=[DECISION])
    before = (await env.ok(agent, "self.get_pipeline", {}))["version"]
    refused = await env.call(
        agent,
        "self.set_pipeline_settings",
        {
            "decision_model": {"provider": "openrouter", "model": "x/other"},
            "reason": "try",
        },
    )
    assert refused.error_code == "model_not_allowed"
    assert (await env.ok(agent, "self.get_pipeline", {}))["version"] == before
    changed = await env.ok(
        agent,
        "self.set_pipeline_settings",
        {"decision_model": DECISION, "reason": "decision rules"},
    )
    assert changed["changed"] is True
    snapshot = await env.agents.get(agent.id)
    assert snapshot.pipeline.settings.decision_model is not None
    assert snapshot.pipeline.settings.decision_model.model == "gpt-6-luna"
    # The user narrows the allowlist: the service refuses a stale snapshot.
    data = snapshot.definition.to_data()
    data["guardrails"]["models"] = []
    await env.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    stale = await env.tools.executor().execute(
        ToolContext(snapshot, invocation_id="inv-2"),
        "self.set_pipeline_settings",
        {"decision_model": DECISION, "reason": "again"},
    )
    assert stale.error_code == "not_allowed"


async def test_the_api_reads_diffs_and_rolls_back(env: Env) -> None:
    agent = await env.agent()
    a = str(
        (await env.ok(agent, "self.create", {"kind": "rule", "spec": _rule("a")}))["id"]
    )
    await env.ok(agent, "self.set_rule_state", {"rule_id": a, "state": "shadow"})
    base = f"/api/agents/{agent.id}/pipeline"
    status, data = await env.api("GET", base)
    assert status == 200
    assert data["version"] == 2
    assert data["author"] == "agent"
    assert data["config"]["handlers"][0]["state"] == "shadow"
    status, data = await env.api("GET", f"{base}/versions")
    assert status == 200
    assert [v["version"] for v in data["versions"]] == [2, 1]
    assert data["versions"][0]["handlers"] == 1
    status, data = await env.api("GET", f"{base}/versions/1")
    assert status == 200
    assert data["config"]["handlers"][0]["state"] == "draft"
    status, data = await env.api("GET", f"{base}/diff?from=1&to=2")
    assert status == 200
    assert data["diff"]["handlers"]["changed"][0]["to"]["state"] == "shadow"
    status, data = await env.api(
        "POST", f"{base}/versions/1/rollback", {"reason": "too early"}
    )
    assert status == 200, data
    assert data["version"] == 3
    status, data = await env.api("GET", base)
    assert data["author"] == "user"
    assert data["reason"] == "rollback to version 1: too early"
    # Errors.
    status, data = await env.api("GET", f"{base}/versions/9")
    assert (status, data["error"]["code"]) == (404, "unknown_version")
    status, data = await env.api("GET", f"{base}/diff?from=x")
    assert status == 400
    status, data = await env.api("POST", f"{base}/versions/9/rollback")
    assert status == 404
    status, data = await env.api("GET", f"/api/agents/{'0' * 32}/pipeline")
    assert (status, data["error"]["code"]) == (404, "agent_not_found")


async def test_the_wired_router_runs_the_handler_chain(env: Env) -> None:
    """Task-51.1 AC 3 in the default components: router, backtest wrapper,
    rules component and rule engine keep the chain."""
    agent = await env.agent()
    declines = {**_rule("first"), "action": {"type": "template", "template": "decline"}}
    first = str(
        (await env.ok(agent, "self.create", {"kind": "rule", "spec": declines}))["id"]
    )
    second = str(
        (await env.ok(agent, "self.create", {"kind": "rule", "spec": _rule("second")}))[
            "id"
        ]
    )
    for rule_id in (first, second):
        await env.ok(
            agent,
            "self.set_enabled",
            {"kind": "rule", "item_id": rule_id, "enabled": True},
        )
    result = await env.router.invoke(InvocationRequest(agent.id, "invoke"))
    assert (result.status, result.path, result.result) == ("ok", "rule", "second")
    assert result.rule_id == second
    row = await env.db.run(lambda c: router_store.get(c, result.invocation_id))
    assert row is not None
    assert [(s["handler_id"], s["outcome"]) for s in row["handler_chain"]] == [
        (first, "declined"),
        (second, "answered"),
    ]
    assert row["handler_chain"][0]["reason"] == "the action declined"
    snapshot = await env.agents.get(agent.id)
    assert row["pipeline_version"] == snapshot.pipeline_version


async def test_a_rollback_refuses_settings_that_the_core_now_forbids(
    env: Env,
) -> None:
    """Review fix: the core narrowed its allowlist after the old version."""
    agent = await env.agent(guardrails__models=[DECISION])
    await env.ok(
        agent,
        "self.set_pipeline_settings",
        {"decision_model": DECISION, "reason": "decision rules"},
    )
    await env.ok(
        agent, "self.set_pipeline_settings", {"decision_model": None, "reason": "off"}
    )
    snapshot = await env.agents.get(agent.id)
    data = snapshot.definition.to_data()
    data["guardrails"]["models"] = []
    await env.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    refused = await env.call(
        agent, "self.rollback_pipeline", {"version": 1, "reason": "back"}
    )
    assert refused.error_code == "not_allowed"
    status, body = await env.api(
        "POST", f"/api/agents/{agent.id}/pipeline/versions/1/rollback"
    )
    assert (status, body["error"]["code"]) == (422, "not_allowed")
    current = await env.ok(agent, "self.get_pipeline", {})
    assert current["version"] == 2
    assert current["config"]["settings"]["decision_model"] is None


async def test_the_api_reads_the_statistics_of_each_handler(env: Env) -> None:
    """Task-51.6: one request gives the stats of each live handler, in order."""
    agent = await env.agent()
    a = str(
        (await env.ok(agent, "self.create", {"kind": "rule", "spec": _rule("a")}))["id"]
    )
    b = str(
        (await env.ok(agent, "self.create", {"kind": "rule", "spec": _rule("b")}))["id"]
    )

    def record(conn: Any) -> None:
        conn.execute(
            "UPDATE rule_stats SET matched = 7, answered = 4, declined = 2,"
            " errors = 1, cost_pusd = 250000000000, last_error = 'boom'"
            " WHERE rule_id = ?",
            (b,),
        )
        conn.commit()

    await env.db.run(record)
    base = f"/api/agents/{agent.id}/pipeline"
    status, data = await env.api("GET", f"{base}/stats")
    assert status == 200, data
    handlers = data["handlers"]
    assert [h["handler_id"] for h in handlers] == [a, b]
    assert handlers[0]["matched"] == 0
    assert handlers[0]["version"] == 1
    second = handlers[1]
    assert (second["matched"], second["answered"], second["declined"]) == (7, 4, 2)
    assert second["errors"] == 1
    assert second["cost_usd"] == pytest.approx(0.25)
    assert second["last_error"] == "boom"
    # A deleted handler is not in the list.
    await env.ok(agent, "self.delete", {"kind": "rule", "item_id": a})
    status, data = await env.api("GET", f"{base}/stats")
    assert [h["handler_id"] for h in data["handlers"]] == [b]
    status, data = await env.api("GET", f"/api/agents/{'0' * 32}/pipeline/stats")
    assert (status, data["error"]["code"]) == (404, "agent_not_found")
