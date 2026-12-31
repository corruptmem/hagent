"""The agents management API, end to end through the HTTP server."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import AgentsComponent
from hagent_app.app import App, AppContext
from hagent_app.config import Config
from hagent_app.http import ChangeEvent, HttpServer
from hagent_app.providers.cache import CacheTable
from hagent_app.providers.catalogue import ModelCatalogue
from hagent_app.providers.prices import PriceTable
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.wait import WAIT_SECONDS


@dataclass
class Api:
    session: aiohttp.ClientSession
    base: str
    ctx: AppContext
    events: list[ChangeEvent]

    async def call(
        self, method: str, path: str, body: Any = None, **params: str
    ) -> tuple[int, Any]:
        async with self.session.request(
            method, self.base + path, json=body, params=params or None
        ) as resp:
            return resp.status, await resp.json()

    async def create(self, **changes: Any) -> dict[str, Any]:
        status, data = await self.call(
            "POST", "/api/agents", {"definition": definition(**changes)}
        )
        assert status == 201, data
        return data  # type: ignore[no-any-return]

    async def put(self, agent: dict[str, Any], **changes: Any) -> tuple[int, Any]:
        new = json.loads(json.dumps(agent["definition"]))
        for key, value in changes.items():
            target = new
            *parents, last = key.split("__")
            for part in parents:
                target = target[part]
            target[last] = value
        return await self.call(
            "PUT",
            f"/api/agents/{agent['id']}",
            {"definition": new, "base_version": agent["version"]},
        )


# The lifetime table of the cache tests (task-29).
# The catalogue lists the models of the table (TASK-156).
CACHE_TABLE = CacheTable(catalogue=ModelCatalogue(PriceTable()))


@pytest.fixture
async def api(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Api]:
    CACHE_TABLE.set_overrides({})
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path)
    http = HttpServer(host="127.0.0.1", port=0)
    agents = AgentsComponent(
        http.events,
        default_budget=lambda _kind: 0.75,
    )
    http.add_routes(agents.routes())
    events: list[ChangeEvent] = []
    http.events.subscribe(events.append)
    app = App(config, [agents, http])
    ctx = await app.start()
    try:
        async with aiohttp.ClientSession() as session:
            yield Api(session, f"http://127.0.0.1:{http.port}", ctx, events)
    finally:
        await app.stop()


# ------------------------------------------------------------- create


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("coalesce", False),
        ("coalesce", 1),
        ("coalesce_max_changes", 100.0),
        ("coalesce_sources", ["event"]),
        ("coalesce_max_changes", 10),
    ],
)
async def test_a_merge_setting_with_no_effect_is_refused(
    api: Api, field: str, value: Any
) -> None:
    """TASK-292.24. A client that sends the old defaults loses nothing, so the app
    takes them."""
    same = {
        "coalesce": True,
        "coalesce_sources": ["event", "schedule"],
        "coalesce_max_changes": 100,
    }
    agent = await api.create(concurrency=same)
    status, data = await api.put(agent, concurrency={**same, field: value})
    assert (status, data["error"]["code"]) == (422, "definition_invalid")
    assert [d["loc"] for d in data["error"]["details"]] == [["concurrency", field]]


async def test_bad_bodies(api: Api) -> None:
    async with api.session.post(api.base + "/api/agents", data=b"{nope") as resp:
        assert resp.status == 400
        assert (await resp.json())["error"]["code"] == "invalid_json"
    assert (await api.call("POST", "/api/agents", [1]))[0] == 400
    assert (await api.call("POST", "/api/agents", {"x": 1}))[0] == 400


# ----------------------------------------------------- edit, versions


async def test_edit_creates_versions(api: Api) -> None:
    agent = await api.create()
    status, v2 = await api.put(agent, budget__daily_usd=1.25)
    assert status == 200
    assert v2["version"] == 2
    status, v3 = await api.put(v2, name="Heating 2")
    assert v3["version"] == 3
    assert v3["name"] == "Heating 2"

    status, data = await api.call("GET", f"/api/agents/{agent['id']}/versions")
    assert [v["version"] for v in data["versions"]] == [3, 2, 1]
    assert [v["change"] for v in data["versions"]] == ["edit", "edit", "create"]

    status, old = await api.call("GET", f"/api/agents/{agent['id']}/versions/1")
    assert status == 200
    # The definition named no budget: it follows the settings default.
    assert old["definition"]["budget"]["daily_usd"] is None
    status, data = await api.call("GET", f"/api/agents/{agent['id']}/versions/9")
    assert status == 404
    assert data["error"]["code"] == "version_not_found"


async def test_edit_checks_base_version(api: Api) -> None:
    agent = await api.create()
    _, v2 = await api.put(agent, budget__daily_usd=2)
    status, data = await api.put(agent, budget__daily_usd=3)
    assert status == 409
    assert data["error"]["code"] == "version_conflict"
    assert data["error"]["details"] == {"current_version": v2["version"]}


async def test_diff_and_restore(api: Api) -> None:
    agent = await api.create()
    _, v2 = await api.put(
        agent,
        budget__daily_usd=2,
        tools__ha__control={"entities": ["climate.x"]},
        tools__ha__services={"any": True},
    )
    status, data = await api.call(
        "GET", f"/api/agents/{agent['id']}/diff", **{"from": "1", "to": "2"}
    )
    assert status == 200
    assert data["changes"] == [
        {"path": "budget.daily_usd", "old": None, "new": 2},
        {"path": "tools.ha.control.entities", "old": [], "new": ["climate.x"]},
        {"path": "tools.ha.services.any", "old": False, "new": True},
    ]
    status, _ = await api.call("GET", f"/api/agents/{agent['id']}/diff", to="2")
    assert status == 400

    status, v3 = await api.call(
        "POST", f"/api/agents/{agent['id']}/versions/1/restore", {"base_version": 2}
    )
    assert status == 200
    assert v3["version"] == 3
    assert v3["definition"] == agent["definition"]
    _, versions = await api.call("GET", f"/api/agents/{agent['id']}/versions")
    assert versions["versions"][0]["change"] == "restore"
    assert versions["versions"][0]["source_version"] == 1
    # The restore keeps every version: version 2 is still there.
    _, old = await api.call("GET", f"/api/agents/{agent['id']}/versions/2")
    assert old["definition"] == v2["definition"]

    status, data = await api.call(
        "POST", f"/api/agents/{agent['id']}/versions/2/restore", {"base_version": 1}
    )
    assert status == 409


# ------------------------------------------------- copy, enable, delete


async def test_delete(api: Api) -> None:
    agent = await api.create()
    url = f"/api/agents/{agent['id']}"
    # An older client still sends the choice of the private store.
    status, body = await api.call("DELETE", url, private_store="delete")
    assert (status, body) == (200, {"deleted": True})
    assert (await api.call("GET", url))[0] == 404


# --------------------------------------------------------- WebSocket


async def test_events_websocket(api: Api) -> None:
    async with api.session.ws_connect(api.base + "/api/events") as ws:
        ready = await ws.receive_json(timeout=WAIT_SECONDS)
        assert ready["action"] == "ready"
        agent = await api.create()
        event = await ws.receive_json(timeout=WAIT_SECONDS)
        assert event == {
            "topic": "agents",
            "action": "created",
            "id": agent["id"],
            "data": {"version": 1, "enabled": True},
        }
        await api.put(agent, budget__daily_usd=3)
        event = await ws.receive_json(timeout=WAIT_SECONDS)
        assert event["action"] == "updated"
        assert event["data"]["version"] == 2


async def test_a_save_refuses_a_result_schema_that_the_app_refuses(api: Api) -> None:
    """TASK-66.8.4 re-review S1: create and save run the safe validator on
    ``result.schema``. The API gives the reason."""
    refused = {
        "type": "object",
        "properties": {"a": {"type": "string", "pattern": "(?=a)"}},
    }
    status, data = await api.call(
        "POST",
        "/api/agents",
        {"definition": definition(result={"type": "structured", "schema": refused})},
    )
    assert status == 422, data
    assert data["error"]["code"] == "definition_invalid"
    [issue] = data["error"]["details"]
    assert issue["loc"] == ["result", "schema"]
    assert issue["type"] == "invalid_schema"
    assert "look-around" in issue["msg"]
    agent = await api.create()
    status, data = await api.put(
        agent, result={"type": "structured", "schema": refused}
    )
    assert status == 422, data
    assert data["error"]["details"][0]["loc"] == ["result", "schema"]
    status, data = await api.put(
        agent, result={"type": "structured", "schema": {"type": "object"}}
    )
    assert status == 200, data


# ----------------------------------------------------- cache lifetime


# ------------------------------------------------- the egress (TASK-210.39)


OLD_HA = {
    "level": "control",
    "scope": {"entities": ["light.kitchen"]},
    "services": ["light.turn_on"],
}
NEW_HA = {
    "read": {
        "all": False,
        "entities": [],
        "devices": [],
        "areas": [],
        "floors": [],
        "labels": [],
        "domains": [],
    },
    "control": {
        "all": False,
        "entities": ["light.kitchen", "input_boolean.guest"],
        "devices": [],
        "areas": [],
        "floors": [],
        "labels": [],
        "domains": [],
    },
    "services": {"any": False, "allow": ["light.turn_on"]},
    "admin": False,
}


def _old_form(data: dict[str, Any]) -> dict[str, Any]:
    old: dict[str, Any] = json.loads(json.dumps(data))
    old["tools"]["ha"] = OLD_HA
    old["outputs"] = ["input_boolean.guest"]
    return old


async def test_a_stored_old_definition_loads_in_the_new_form(api: Api) -> None:
    """TASK-248.1 AC3: a version row of the old form (before TASK-248) loads
    and converts on each read path. No migration changes the row."""
    agent = await api.create()
    old = _old_form(agent["definition"])

    def store_old(conn: Any) -> None:
        conn.execute(
            "UPDATE agent_versions SET definition = ? WHERE agent_id = ?",
            (json.dumps(old), agent["id"]),
        )

    await api.ctx.db.run(store_old)
    status, loaded = await api.call("GET", f"/api/agents/{agent['id']}")
    assert status == 200, loaded
    assert loaded["definition"]["tools"]["ha"] == NEW_HA
    assert "outputs" not in loaded["definition"]
    status, version = await api.call("GET", f"/api/agents/{agent['id']}/versions/1")
    assert status == 200, version
    assert version["definition"]["tools"]["ha"] == NEW_HA
    # The converted form is the same definition: a save adds no version.
    status, same = await api.call(
        "PUT",
        f"/api/agents/{agent['id']}",
        {"definition": loaded["definition"], "base_version": 1},
    )
    assert (status, same["version"]) == (200, 1)
    # The diff against the old row shows only the real change.
    status, v2 = await api.put(loaded, budget__daily_usd=2)
    assert status == 200, v2
    status, diff = await api.call(
        "GET", f"/api/agents/{agent['id']}/diff", **{"from": "1", "to": "2"}
    )
    assert status == 200, diff
    assert diff["changes"] == [{"path": "budget.daily_usd", "old": None, "new": 2}]
