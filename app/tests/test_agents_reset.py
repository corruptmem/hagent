"""Reset an agent to its default definition (task-32).

An agent with a built-in definition returns to it. Another agent returns to
the new-agent defaults and keeps its name unless the request says otherwise.
Each reset is a normal new version, so a version restore undoes it.
"""

from __future__ import annotations

from typing import Any

from test_agents_api import Api
from test_agents_api import api as api_fixture

api = api_fixture  # the fixture of the agents API tests


async def _changed_agent(api: Api) -> dict[str, Any]:
    return await api.create(
        budget__daily_usd=2, tools__ha__control={"entities": ["climate.x"]}
    )


async def test_agent_defaults(api: Api) -> None:
    agent = await api.create()
    assert "builtin" not in agent
    status, data = await api.call("GET", f"/api/agents/{agent['id']}/defaults")
    assert status == 200, data
    assert "builtin" not in data
    assert data["definition"]["name"] == "Heating"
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
    assert {"budget.daily_usd", "tools.ha.control.entities"} <= paths
    assert "name" not in paths
    _, now = await api.call("GET", f"/api/agents/{agent['id']}")
    assert now["version"] == agent["version"]


async def test_reset_keeps_the_name(api: Api) -> None:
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
    assert d["tools"]["ha"]["control"]["entities"] == []
    assert d["budget"]["daily_usd"] is None
    _, versions = await api.call("GET", f"/api/agents/{agent['id']}/versions")
    assert versions["versions"][0]["change"] == "edit"
    assert api.events[-1].action == "updated"


async def test_reset_without_keep_drops_the_name(api: Api) -> None:
    agent = await _changed_agent(api)
    status, data = await api.call(
        "POST",
        f"/api/agents/{agent['id']}/reset",
        {"keep": {"name": False}},
    )
    assert status == 200, data
    assert data["definition"]["name"] == "New agent"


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


async def test_reset_errors(api: Api) -> None:
    agent = await api.create()
    url = f"/api/agents/{agent['id']}/reset"
    for body in (
        {"keep": {"rules": True}},
        {"keep": {"knowledge": True}},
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
