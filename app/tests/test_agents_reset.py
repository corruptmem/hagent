"""Reset an agent to its default definition (task-32).

An agent with a built-in definition returns to it. Another agent returns to
the new-agent defaults and keeps its name and knowledge attachments unless
the request says otherwise. Each reset is a normal new version, so a
version restore undoes it.
"""

from __future__ import annotations

from typing import Any

from hagent_app.agents import store
from hagent_app.agents.definition import AgentDefinition
from test_agents_api import Api
from test_agents_api import api as api_fixture

api = api_fixture  # the fixture of the agents API tests

SHARED_STORE = "d" * 32


async def _shared_store(api: Api) -> None:
    def run(conn: Any) -> None:
        conn.execute(
            "INSERT INTO knowledge_stores (id, name, description, private, "
            "created_at) VALUES (?, 'shared', '', 0, '2026-01-01')",
            (SHARED_STORE,),
        )
        conn.commit()

    await api.ctx.db.run(run)


async def _changed_agent(api: Api) -> dict[str, Any]:
    await _shared_store(api)
    agent = await api.create(
        retrieval={"mode": "all", "result_count": 9, "token_limit": 1000},
        wake_up={"min_interval_seconds": 7200, "note": None},
    )
    knowledge = [
        *agent["definition"]["knowledge"],
        {"store_id": SHARED_STORE, "access": "read", "inject_main": False},
    ]
    status, agent = await api.put(agent, knowledge=knowledge)
    assert status == 200, agent
    return agent  # type: ignore[no-any-return]


async def test_agent_defaults_and_builtin_flag(api: Api) -> None:
    agent = await api.create()
    assert agent["builtin"] is False
    status, data = await api.call("GET", f"/api/agents/{agent['id']}/defaults")
    assert status == 200, data
    assert data["builtin"] is False
    assert data["definition"]["name"] == "Heating"
    assert data["definition"]["knowledge"] == agent["definition"]["knowledge"]
    assert data["definition"]["instructions"] == "Describe what the agent is for."
    # The reset keeps the agent on the default budget of the settings.
    assert data["definition"]["budget"]["daily_usd"] is None


async def test_preview_lists_changes_and_saves_nothing(api: Api) -> None:
    agent = await _changed_agent(api)
    status, data = await api.call(
        "POST", f"/api/agents/{agent['id']}/reset", {"preview": True}
    )
    assert status == 200, data
    paths = {c["path"] for c in data["changes"]}
    assert {
        "retrieval.mode",
        "retrieval.result_count",
        "wake_up.min_interval_seconds",
    } <= paths
    assert "name" not in paths
    assert "knowledge" not in paths
    _, now = await api.call("GET", f"/api/agents/{agent['id']}")
    assert now["version"] == agent["version"]


async def test_reset_keeps_name_store_and_attachments(api: Api) -> None:
    agent = await _changed_agent(api)
    status, data = await api.call(
        "POST",
        f"/api/agents/{agent['id']}/reset",
        {"base_version": agent["version"]},
    )
    assert status == 200, data
    assert data["version"] == agent["version"] + 1
    d = data["definition"]
    assert d["name"] == "Heating"
    assert d["retrieval"]["mode"] == "off"
    assert d["wake_up"]["min_interval_seconds"] is None
    assert d["budget"]["daily_usd"] is None
    assert d["knowledge"] == agent["definition"]["knowledge"]
    assert data["private_store"] == agent["private_store"]
    _, versions = await api.call("GET", f"/api/agents/{agent['id']}/versions")
    assert versions["versions"][0]["change"] == "edit"
    assert api.events[-1].action == "updated"


async def test_reset_without_keep_drops_name_and_shared_attachments(
    api: Api,
) -> None:
    agent = await _changed_agent(api)
    status, data = await api.call(
        "POST",
        f"/api/agents/{agent['id']}/reset",
        {"keep": {"name": False, "knowledge": False}},
    )
    assert status == 200, data
    d = data["definition"]
    assert d["name"] == "New agent"
    # The private store always stays attached, with the default settings.
    assert d["knowledge"] == [
        {
            "store_id": agent["private_store"]["id"],
            "access": "read_write",
            "inject_main": True,
        }
    ]


async def test_undo_reset_through_version_restore(api: Api) -> None:
    agent = await _changed_agent(api)
    _, reset = await api.call("POST", f"/api/agents/{agent['id']}/reset", {})
    status, restored = await api.call(
        "POST",
        f"/api/agents/{agent['id']}/versions/{agent['version']}/restore",
        {"base_version": reset["version"]},
    )
    assert status == 200, restored
    assert restored["definition"] == agent["definition"]
    assert restored["version"] == reset["version"] + 1


async def test_builtin_agent_returns_to_its_builtin_definition(api: Api) -> None:
    builtin = AgentDefinition.model_validate(
        {
            "name": "Built-in test agent",
            "instructions": "The built-in instructions.",
            "models": {"chat": {"provider": "openrouter", "model": "vendor/model"}},
            "tools": {"self": True},
        },
        by_alias=True,
        strict=False,
    )
    created = await api.ctx.db.run(
        lambda c: store.create_agent(c, builtin, builtin=builtin)
    )
    agent_id = created.id
    _, agent = await api.call("GET", f"/api/agents/{agent_id}")
    assert agent["builtin"] is True
    status, agent = await api.put(
        agent, name="Renamed", instructions="Changed by a person."
    )
    assert status == 200, agent

    _, defaults = await api.call("GET", f"/api/agents/{agent_id}/defaults")
    assert defaults["builtin"] is True
    assert defaults["definition"]["instructions"] == "The built-in instructions."

    # The keep choices do not apply to a built-in definition.
    status, data = await api.call(
        "POST", f"/api/agents/{agent_id}/reset", {"keep": {"name": True}}
    )
    assert status == 200, data
    d = data["definition"]
    assert d["name"] == "Built-in test agent"
    assert d["instructions"] == "The built-in instructions."
    assert d["models"]["chat"]["model"] == "vendor/model"
    assert d["tools"]["self"] is True
    assert d["knowledge"][0]["store_id"] == created.private_store.id  # type: ignore[union-attr]

    status, restored = await api.call(
        "POST", f"/api/agents/{agent_id}/versions/{agent['version']}/restore", {}
    )
    assert status == 200, restored
    assert restored["definition"]["instructions"] == "Changed by a person."


async def test_set_builtin_definition(api: Api) -> None:
    agent = await api.create()
    builtin = AgentDefinition.model_validate(
        {**agent["definition"], "instructions": "New built-in text."},
        by_alias=True,
        strict=False,
    )
    await api.ctx.db.run(
        lambda c: store.set_builtin_definition(c, agent["id"], builtin)
    )
    _, data = await api.call("GET", f"/api/agents/{agent['id']}")
    assert data["builtin"] is True
    await api.ctx.db.run(lambda c: store.set_builtin_definition(c, agent["id"], None))
    _, data = await api.call("GET", f"/api/agents/{agent['id']}")
    assert data["builtin"] is False


async def test_reset_errors(api: Api) -> None:
    agent = await api.create()
    url = f"/api/agents/{agent['id']}/reset"
    for body in (
        {"keep": {"rules": True}},
        {"keep": {"name": "yes"}},
        {"preview": 1},
        {"other": 1},
    ):
        status, data = await api.call("POST", url, body)
        assert (status, data["error"]["code"]) == (400, "invalid_body"), body
    status, data = await api.call("POST", url, {"base_version": 99})
    assert (status, data["error"]["code"]) == (409, "version_conflict")
    status, data = await api.call("POST", f"/api/agents/{'f' * 32}/reset", {})
    assert (status, data["error"]["code"]) == (404, "agent_not_found")
