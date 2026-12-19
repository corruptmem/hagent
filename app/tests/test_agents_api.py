"""The agents management API, end to end through the HTTP server."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer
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

    async def stores(self) -> list[dict[str, Any]]:
        def read(conn: Any) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT * FROM knowledge_stores WHERE deleted_at IS NULL ORDER BY name"
            )
            return [dict(r) for r in rows]

        return await self.ctx.db.run(read)


# The lifetime table of the cache tests (task-29).
# The catalogue lists the models of the table (TASK-156).
CACHE_TABLE = CacheTable(catalogue=ModelCatalogue(PriceTable()))


# A model ID that the app does not know.
TYPO = "gpt-6.2-sool"


@pytest.fixture
async def api(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Api]:
    CACHE_TABLE.set_overrides({})
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path)
    http = HttpServer(host="127.0.0.1", port=0)
    agents = AgentsComponent(
        http.events,
        default_budget=lambda _kind: 0.75,
        cache_table=CACHE_TABLE,
        default_cache_lifetime=lambda _kind: "12h",
        # The app knows each model but this typing error (TASK-157).
        model_known=lambda _provider, model: model != TYPO,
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


async def test_create_rejects_invalid_definition(api: Api) -> None:
    status, data = await api.call(
        "POST",
        "/api/agents",
        # Services with no HA scope (TASK-248).
        {"definition": definition(tools__ha={"services": {"any": True}})},
    )
    assert status == 422
    assert data["error"]["code"] == "definition_invalid"
    assert data["error"]["details"][0]["msg"]
    assert await api.stores() == []


async def test_a_save_refuses_a_model_that_the_app_does_not_know(api: Api) -> None:
    """TASK-156 review S2: a typing error in a model fails at the save
    (model_unknown), not at each turn."""
    typo = {"provider": "openai", "model": TYPO}
    status, data = await api.call(
        "POST", "/api/agents", {"definition": definition(models={"chat": typo})}
    )
    assert status == 422
    assert data["error"]["code"] == "definition_invalid"
    assert data["error"]["details"] == [
        {
            "loc": ["models", "chat"],
            "msg": data["error"]["details"][0]["msg"],
            "type": "model_unknown",
        }
    ]
    assert TYPO in data["error"]["details"][0]["msg"]


async def test_create_rejects_unknown_store(api: Api) -> None:
    status, data = await api.call(
        "POST",
        "/api/agents",
        {"definition": definition(knowledge=[{"store_id": "b" * 32}])},
    )
    assert status == 422
    assert data["error"]["details"][0]["type"] == "store_not_found"
    assert await api.stores() == []


async def test_bad_bodies(api: Api) -> None:
    async with api.session.post(api.base + "/api/agents", data=b"{nope") as resp:
        assert resp.status == 400
        assert (await resp.json())["error"]["code"] == "invalid_json"
    assert (await api.call("POST", "/api/agents", [1]))[0] == 400
    assert (await api.call("POST", "/api/agents", {"x": 1}))[0] == 400


async def test_names_are_unique(api: Api) -> None:
    await api.create()
    status, data = await api.call(
        "POST", "/api/agents", {"definition": definition(name="heating")}
    )
    assert status == 409
    assert data["error"]["code"] == "name_conflict"


async def test_unknown_agent_and_route(api: Api) -> None:
    status, data = await api.call("GET", f"/api/agents/{'0' * 32}")
    assert status == 404
    assert data["error"]["code"] == "agent_not_found"
    status, data = await api.call("GET", "/api/nothing")
    assert status == 404
    assert data["error"]["code"] == "not_found"


async def test_list_schema_and_defaults(api: Api) -> None:
    await api.create(name="B agent")
    await api.create(name="a agent")
    status, data = await api.call("GET", "/api/agents")
    assert status == 200
    assert [a["name"] for a in data["agents"]] == ["a agent", "B agent"]
    assert "definition" not in data["agents"][0]
    assert data["agents"][0]["kind"] == "code"
    assert data["agents"][0]["mode"] == "live"
    status, schema = await api.call("GET", "/api/agents/schema")
    assert status == 200
    assert "budget" in schema["properties"]
    # A new agent takes the default agent budget of the settings.
    status, defaults = await api.call("GET", "/api/agents/defaults")
    assert defaults["definition"]["budget"]["daily_usd"] == 0.75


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


async def test_unchanged_edit_adds_no_version(api: Api) -> None:
    agent = await api.create()
    count = len(api.events)
    status, same = await api.put(agent)
    assert status == 200
    assert same["version"] == 1
    assert len(api.events) == count


def _drop_effort(data: dict[str, Any]) -> dict[str, Any]:
    """The definition as a client from before task-40 sends it."""
    data = json.loads(json.dumps(data))
    for ref in data["models"].values():
        if isinstance(ref, dict):
            ref.pop("reasoning_effort", None)
    return data


async def test_a_definition_from_before_reasoning_effort_loads_and_saves_unchanged(
    api: Api,
) -> None:
    """Task-40 AC6: a stored definition without the field loads, and a save
    of the same definition adds no version."""
    agent = await api.create(
        models={"chat": {"provider": "openai", "model": "gpt-5-mini"}}
    )
    old = _drop_effort(agent["definition"])
    assert "reasoning_effort" not in json.dumps(old)

    def store_old(conn: Any) -> None:
        conn.execute(
            "UPDATE agent_versions SET definition = ? WHERE agent_id = ?",
            (json.dumps(old), agent["id"]),
        )

    await api.ctx.db.run(store_old)
    status, loaded = await api.call("GET", f"/api/agents/{agent['id']}")
    assert status == 200
    assert loaded["definition"]["models"]["chat"]["reasoning_effort"] is None
    # An old client sends no field; a new client sends null. Neither is a change.
    for body in (old, loaded["definition"]):
        status, same = await api.call(
            "PUT",
            f"/api/agents/{agent['id']}",
            {"definition": body, "base_version": 1},
        )
        assert status == 200, same
        assert same["version"] == 1
    status, changed = await api.put(loaded, models__chat__reasoning_effort="high")
    assert status == 200
    assert changed["version"] == 2
    assert changed["definition"]["models"]["chat"]["reasoning_effort"] == "high"


async def test_the_core_fields_round_trip_through_the_api(api: Api) -> None:
    """Task-51.1: skills and guardrails save and load. TASK-157 and
    TASK-160: an old client that still sends the model allowlist or the
    minimum wake-up is accepted, and the app drops the field."""
    agent = await api.create(
        skills=[{"name": "heating-review", "version": 2}],
        guardrails={
            "models": [
                {
                    "provider": "openai",
                    "model": "gpt-6-luna",
                    "max_input_usd_per_mtok": 1,
                }
            ],
            "max_chain_depth": 4,
        },
        wake_up={"min_interval_seconds": 7200, "note": "Check the pipeline."},
    )
    d = agent["definition"]
    assert d["skills"] == [{"name": "heating-review", "version": 2}]
    assert "models" not in d["guardrails"]
    assert d["guardrails"]["max_chain_depth"] == 4
    status, again = await api.put(
        agent, guardrails__models=[{"provider": "acme", "model": "x"}]
    )
    assert status == 200, again
    assert "models" not in again["definition"]["guardrails"]
    assert "wake_up" not in d
    assert agent["prompts"]["review_prompt"]["level"] == "default"
    status, bad = await api.put(agent, review={"enabled": True})
    assert status == 422, bad


async def test_reasoning_effort_is_validated(api: Api) -> None:
    """Task-40 AC1: provider-neutral values only, and none on the decision
    model. The schema describes the field."""
    agent = await api.create()
    status, data = await api.put(agent, models__chat__reasoning_effort="extreme")
    assert status == 422
    assert ["models", "chat", "reasoning_effort"] in [
        e["loc"] for e in data["error"]["details"]
    ]
    for value in ("minimal", "low", "medium", "high", None):
        status, agent = await api.put(agent, models__chat__reasoning_effort=value)
        assert status == 200, agent
        assert agent["definition"]["models"]["chat"]["reasoning_effort"] == value
    status, schema = await api.call("GET", "/api/agents/schema")
    ref = schema["$defs"]["ModelRef"]["properties"]["reasoning_effort"]
    assert ref["anyOf"][0]["enum"] == ["minimal", "low", "medium", "high"]
    assert "AllowedModel" not in schema["$defs"]
    assert "models" not in schema["$defs"]["Guardrails"]["properties"]


async def test_edit_checks_base_version(api: Api) -> None:
    agent = await api.create()
    _, v2 = await api.put(agent, budget__daily_usd=2)
    status, data = await api.put(agent, budget__daily_usd=3)
    assert status == 409
    assert data["error"]["code"] == "version_conflict"
    assert data["error"]["details"] == {"current_version": v2["version"]}


async def test_edit_validates(api: Api) -> None:
    agent = await api.create()
    status, _ = await api.put(agent, tools__ha={"level": "root"})
    assert status == 422
    other = await api.create(name="Other")
    status, _ = await api.put(agent, name="other")
    assert status == 409
    assert other["version"] == 1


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


async def test_turn_off_adds_no_version(api: Api) -> None:
    agent = await api.create()
    status, off = await api.call(
        "PUT", f"/api/agents/{agent['id']}/enabled", {"enabled": False}
    )
    assert status == 200
    assert off["enabled"] is False
    assert off["version"] == 1
    assert api.events[-1].data["enabled"] is False
    status, _ = await api.call(
        "PUT", f"/api/agents/{agent['id']}/enabled", {"enabled": "no"}
    )
    assert status == 400


async def test_delete_and_delete_store(api: Api) -> None:
    agent = await api.create()
    status, _ = await api.call(
        "DELETE", f"/api/agents/{agent['id']}", private_store="delete"
    )
    assert status == 200
    assert await api.stores() == []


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


async def test_api_returns_503_before_start() -> None:
    agents = AgentsComponent(HttpServer().events)
    server = HttpServer()
    server.add_routes(agents.routes())
    async with TestClient(TestServer(server.make_app())) as client:
        resp = await client.get("/api/agents")
        assert resp.status == 503
        assert (await resp.json())["error"]["code"] == "not_ready"


# ----------------------------------------------------- cache lifetime


async def test_cache_lifetime_table_route(api: Api) -> None:
    status, data = await api.call("GET", "/api/agents/cache-lifetimes")
    assert status == 200
    assert data["default_cache_lifetime"] == "12h"
    assert [x["id"] for x in data["lifetimes"]] == [
        "in_memory",
        "5m",
        "30m",
        "1h",
        "12h",
        "24h",
    ]
    luna = data["models"]["openai:gpt-6-luna"]
    assert luna["form"] == "openai_ttl"
    assert [x["effect"] for x in luna["lifetimes"]] == [
        "30 minutes: cache writes cost 1.25x input",
        "12 hours: cache writes cost 2.5x input",
    ]


# ------------------------------------------------- the egress (TASK-210.39)


async def test_the_egress_hosts_of_a_machine_agent(api: Api) -> None:
    agent = await api.create(kind="machine")
    assert agent["definition"]["machine"]["egress"] == []
    hosts = ["Example.com.:443", "*.Example.ORG:80", "example.com:443"]
    status, data = await api.put(agent, machine__egress=hosts)
    assert status == 200, data
    kept = data["definition"]["machine"]["egress"]
    assert kept == ["example.com:443", "*.example.org:80"]
    for bad in ("example.com", "*:443", "http://example.com:80", "0x7f.1:80"):
        status, error = await api.put(data, machine__egress=[bad])
        assert (status, error["error"]["code"]) == (422, "definition_invalid"), bad


async def test_another_kind_has_no_egress_hosts(api: Api) -> None:
    for kind in ("code",):
        agent = await api.create(kind=kind, name=f"A {kind} agent")
        status, error = await api.put(agent, machine={"egress": ["example.com:443"]})
        assert (status, error["error"]["code"]) == (422, "definition_invalid")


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


async def test_the_api_accepts_the_old_form_for_the_transition(api: Api) -> None:
    """TASK-248.1: docs/api.md, "The old form". A body of the old form
    converts and gives the new form back."""
    full = (await api.create())["definition"]
    status, created = await api.call(
        "POST",
        "/api/agents",
        {"definition": {**_old_form(full), "name": "Old form"}},
    )
    assert status == 201, created
    assert created["definition"]["tools"]["ha"] == NEW_HA
    body = _old_form(created["definition"])
    body["budget"]["daily_usd"] = 3
    status, saved = await api.call(
        "PUT",
        f"/api/agents/{created['id']}",
        {"definition": body, "base_version": created["version"]},
    )
    assert status == 200, saved
    assert saved["definition"]["tools"]["ha"] == NEW_HA
    assert saved["definition"]["budget"]["daily_usd"] == 3
    assert "outputs" not in saved["definition"]


@pytest.mark.parametrize("level", [[], {"a": 1}, 3])
async def test_a_malformed_old_level_is_definition_invalid(
    api: Api, level: Any
) -> None:
    """TASK-248.1 review, F6: a non-string old ``level`` gives
    ``definition_invalid``, not an internal error."""
    full = (await api.create())["definition"]
    body = {**full, "name": "Bad level"}
    body["tools"] = {**full["tools"], "ha": {"level": level}}
    status, data = await api.call("POST", "/api/agents", {"definition": body})
    assert status == 422, data
    assert data["error"]["code"] == "definition_invalid"
    assert data["error"]["details"][0]["type"] == "legacy_ha"
