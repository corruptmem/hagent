"""One stored definition that does not load (TASK-292.20).

A later release can refuse a definition that an earlier one saved. Such an
agent must not stop the app start, the agent list or the other agents. The app
keeps its machine and its triggers, and the operator can restore or delete it.
"""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import store
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.app import App, default_components
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.machine import definition_wake
from hagent_app.router.models import InvocationRequest
from hagent_app.scheduler import store as scheduler_store
from hagent_app.storage import Database
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.wait import polls, wait_until
from test_agents_api import Api, api  # noqa: F401 - a fixture
from test_machine_harness import Env, _env, _status

# A value that the rules refuse, a constant that is not JSON, and no JSON.
BROKEN = {
    "rule": '{"kind": "machine", "name": "Bad", "instructions": 7}',
    "shape": '{"kind": "machine", "name": "Bad", "concurrency": [], "tools": 1}',
    "text": '{"kind": "machine", "name": "Bad"',
    # The conversion of the old HA fields fails on it.
    "legacy": '{"kind": "machine", "name": "Bad", "tools": {"ha": {"level": "read",'
    ' "scope": {"entities": 1}}}, "outputs": ["script.example"]}',
}


def spoil(conn: sqlite3.Connection, agent_id: str, text: str) -> None:
    """Replace the text of the current version."""
    with conn:
        conn.execute(
            "UPDATE agent_versions SET definition = ? WHERE agent_id = ? AND version ="
            " (SELECT current_version FROM agents WHERE id = ?)",
            (text, agent_id, agent_id),
        )


def make(conn: sqlite3.Connection, name: str, versions: int = 1) -> str:
    agent = store.create_agent(
        conn, AgentDefinition.model_validate(definition(name=name))
    )
    for n in range(2, versions + 1):
        store.update_agent(
            conn,
            agent.id,
            AgentDefinition.model_validate(
                definition(name=name, instructions=f"Text {n}.")
            ),
        )
    return agent.id


# ------------------------------------------------------------- the save


@pytest.mark.parametrize("number", ["1e999", "-1e999", "NaN", "Infinity"])
async def test_a_number_that_is_not_finite_is_refused(
    api: Api,  # noqa: F811
    number: str,
) -> None:
    agent = await api.create()
    new = {**agent["definition"], "on_failure": {"mode": "fixed", "value": "N"}}
    body = json.dumps({"definition": new}).replace('"N"', number)
    for method, path in (("POST", ""), ("PUT", f"/{agent['id']}")):
        async with api.session.request(
            method, f"{api.base}/api/agents{path}", data=body.encode()
        ) as resp:
            assert resp.status == 400
            assert (await resp.json())["error"]["code"] == "invalid_json"
    status, now = await api.call("GET", f"/api/agents/{agent['id']}")
    assert (status, now["version"]) == (200, 1)


@pytest.mark.parametrize("number", [math.inf, -math.inf, math.nan])
async def test_a_save_that_does_not_load_again_is_rolled_back(
    tmp_path: Path, number: float
) -> None:
    db = await Database.open(tmp_path / "hagent.db")
    try:
        agent_id = await db.run(lambda c: make(c, "Heating"))
        bad = AgentDefinition.model_validate(
            definition(name="Other", on_failure={"mode": "fixed", "value": number})
        )
        with pytest.raises(DefinitionInvalidError):
            await db.run(lambda c: store.update_agent(c, agent_id, bad))
        with pytest.raises(DefinitionInvalidError):
            await db.run(lambda c: store.create_agent(c, bad))
        agents = await db.run(store.list_agents)
        assert [(a.name, a.version) for a in agents] == [("Heating", 1)]
        rows = await db.run(
            lambda c: c.execute("SELECT COUNT(*) FROM agent_versions").fetchone()[0]
        )
        assert rows == 1
    finally:
        await db.close()


@pytest.mark.parametrize("stored", ['{"kind": "machine"}', "no JSON"])
async def test_a_save_checks_the_text_that_it_stores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: str
) -> None:
    db = await Database.open(tmp_path / "hagent.db")
    try:
        agent_id = await db.run(lambda c: make(c, "Heating"))
        bad = AgentDefinition.model_validate(definition(name="Other"))
        real = AgentDefinition.to_json
        monkeypatch.setattr(
            AgentDefinition, "to_json", lambda d: stored if d is bad else real(d)
        )
        with pytest.raises(DefinitionInvalidError):
            await db.run(lambda c: store.update_agent(c, agent_id, bad))
        with pytest.raises(DefinitionInvalidError):
            await db.run(lambda c: store.create_agent(c, bad))
        rows = await db.run(
            lambda c: c.execute(
                "SELECT a.id, a.name, a.current_version, v.version FROM agents a"
                " JOIN agent_versions v ON v.agent_id = a.id"
            ).fetchall()
        )
        assert [tuple(r) for r in rows] == [(agent_id, "Heating", 1, 1)]
    finally:
        await db.close()


# -------------------------------------------------------------- the API


@pytest.mark.parametrize("text", BROKEN.values(), ids=BROKEN)
async def test_the_list_shows_the_other_agents_and_names_the_bad_one(
    api: Api,  # noqa: F811
    text: str,
) -> None:
    good = await api.create(name="Good")
    bad = await api.create(name="Bad")
    await api.put(bad, instructions="Second.")
    await api.ctx.db.run(lambda c: spoil(c, bad["id"], text))
    status, data = await api.call("GET", "/api/agents")
    assert status == 200
    assert [a["id"] for a in data["agents"]] == [good["id"]]
    [row] = data["unsupported"]
    assert row["problem"]
    del row["problem"]
    assert row == {
        "id": bad["id"],
        "name": "Bad",
        "kind": "machine",
        "version": 2,
        "reason": "definition",
        "restore_version": 1,
    }
    status, error = await api.call("GET", f"/api/agents/{bad['id']}")
    assert (status, error["error"]["code"]) == (404, "agent_not_found")
    assert "does not load" in error["error"]["message"]


@pytest.mark.parametrize("text", BROKEN.values(), ids=BROKEN)
async def test_the_operator_restores_the_bad_agent(
    api: Api,  # noqa: F811
    text: str,
) -> None:
    bad = await api.create(name="Bad")
    await api.put(bad, instructions="Second.")
    await api.ctx.db.run(lambda c: spoil(c, bad["id"], text))
    path = f"/api/agents/{bad['id']}"
    status, data = await api.call("GET", f"{path}/versions")
    assert status == 200
    assert [(v["version"], v["loads"]) for v in data["versions"]] == [
        (2, False),
        (1, True),
    ]
    status, data = await api.call("GET", f"{path}/versions/2")
    assert (status, data["error"]["code"]) == (422, "definition_invalid")
    status, data = await api.call("POST", f"{path}/versions/2/restore")
    assert (status, data["error"]["code"]) == (422, "definition_invalid")
    status, data = await api.call(
        "POST", f"{path}/versions/1/restore", {"base_version": 1}
    )
    assert (status, data["error"]["code"]) == (409, "version_conflict")
    api.events.clear()
    status, data = await api.call("POST", f"{path}/versions/1/restore")
    assert (status, data["version"]) == (200, 3)
    assert data["definition"]["instructions"] == "Keep the rooms warm."
    assert [(e.action, e.id) for e in api.events] == [("updated", bad["id"])]
    data = (await api.call("GET", "/api/agents"))[1]
    assert (len(data["agents"]), data["unsupported"]) == (1, [])


@pytest.mark.parametrize("text", BROKEN.values(), ids=BROKEN)
async def test_the_operator_deletes_the_bad_agent(
    api: Api,  # noqa: F811
    text: str,
) -> None:
    bad = await api.create(name="Bad")
    await api.ctx.db.run(lambda c: spoil(c, bad["id"], text))
    [row] = (await api.call("GET", "/api/agents"))[1]["unsupported"]
    assert row["restore_version"] is None
    # The export gives the text when it is not JSON (TASK-292.23).
    status, data = await api.call("GET", f"/api/agents/{bad['id']}/export")
    assert status == 200
    stored = data["definition"]
    assert (stored if isinstance(stored, str) else json.dumps(stored)) == text
    api.events.clear()
    assert (await api.call("DELETE", f"/api/agents/{bad['id']}"))[0] == 200
    assert [(e.action, e.id) for e in api.events] == [("deleted", bad["id"])]
    assert (await api.call("GET", "/api/agents"))[1]["unsupported"] == []
    # The name is free.
    await api.create(name="Bad")


async def test_a_delete_names_the_version_that_the_person_saw(
    api: Api,  # noqa: F811
) -> None:
    """Another session restored the agent meanwhile: the delete changes nothing."""
    bad = await api.create(name="Bad")
    await api.put(bad, instructions="Second.")
    await api.ctx.db.run(lambda c: spoil(c, bad["id"], BROKEN["rule"]))
    path = f"/api/agents/{bad['id']}"
    assert (await api.call("POST", f"{path}/versions/1/restore"))[0] == 200
    status, data = await api.call("DELETE", path, base_version="2")
    assert (status, data["error"]["code"]) == (409, "version_conflict")
    assert data["error"]["details"] == {"current_version": 3}
    assert (await api.call("GET", path))[1]["version"] == 3
    assert (await api.call("DELETE", path, base_version="x"))[0] == 400
    assert (await api.call("DELETE", path, base_version="3"))[0] == 200


@pytest.mark.parametrize("number", ["NaN", "1e999"])
async def test_the_export_keeps_a_number_that_json_does_not_have(
    api: Api,  # noqa: F811
    number: str,
) -> None:
    agent = await api.create()
    text = '{"kind": "machine", "name": "Heating", "budget": {"daily_usd": N}}'
    text = text.replace("N}", f"{number}}}")
    await api.ctx.db.run(lambda c: spoil(c, agent["id"], text))
    status, data = await api.call("GET", f"/api/agents/{agent['id']}/export")
    assert (status, data["definition"]) == (200, text)


@pytest.mark.parametrize("bad", ["rule", "legacy"])
async def test_an_old_version_that_does_not_load_stops_no_wake(
    tmp_path: Path, bad: str
) -> None:
    """After a restore, the wake compares the versions that load."""
    db = await Database.open(tmp_path / "hagent.db")
    try:
        agent_id = await db.run(lambda c: make(c, "Bad", versions=2))
        await db.run(lambda c: spoil(c, agent_id, BROKEN[bad]))
        await db.run(lambda c: store.restore_version(c, agent_id, 1))
        changed = await db.run(
            lambda c: definition_wake.changed_fields(c, agent_id, 1, 3)
        )
        assert changed == set()
        new = AgentDefinition.model_validate(
            definition(name="Bad", operator_instructions="New.")
        )
        await db.run(lambda c: store.update_agent(c, agent_id, new))
        changed = await db.run(
            lambda c: definition_wake.changed_fields(c, agent_id, 1, 4)
        )
        assert changed == {"operator_instructions"}
    finally:
        await db.close()


# -------------------------------------------------------- the app start


TRIGGER = {"type": "time", "cron": "0 4 * * *", "deliver": "conversation"}


def _seed(conn: sqlite3.Connection, text: str) -> tuple[str, str]:
    good, bad = make(conn, "Good"), make(conn, "Bad")
    with conn:
        conn.execute(
            "INSERT INTO scheduler_items (id, agent_id, kind, spec, created_at,"
            " updated_at) VALUES (?, ?, 'trigger', ?, '2026-12-18', '2026-12-18')",
            ("e" * 32, bad, json.dumps(TRIGGER)),
        )
        # An invocation that ran when the app stopped.
        conn.execute(
            "INSERT INTO invocations (id, agent_id, agent_version, queue_key, source,"
            " source_key, dry_run, status, request, created_at)"
            " VALUES (?, ?, 1, ?, 'invoke', 'x', 0, 'running', ?, ?)",
            (
                "d" * 32,
                bad,
                bad,
                InvocationRequest(agent_id=bad, source="invoke", text="x").to_json(),
                datetime.now(UTC).isoformat(),
            ),
        )
    spoil(conn, bad, text)
    return good, bad


@pytest.mark.parametrize("text", BROKEN.values(), ids=BROKEN)
async def test_the_app_starts(
    fake_ha: FakeHA, tmp_path: Path, text: str, caplog: pytest.LogCaptureFixture
) -> None:
    config = Config(
        ha_url=fake_ha.url,
        ha_token=fake_ha.token,
        data_dir=tmp_path,
        port=0,
        options={"ingress": {"allowed_addresses": ["127.0.0.1"]}},
    )
    db = await Database.open(config.database_path)
    try:
        good, bad = await db.run(lambda c: _seed(c, text))
    finally:
        await db.close()
    components = default_components()
    app = App(config, components)
    ctx = await app.start()
    try:
        assert any(
            "do not load" in r.getMessage() and bad in r.getMessage()
            for r in caplog.records
        )
        http = components[-1]
        assert isinstance(http, HttpServer)
        base = f"http://127.0.0.1:{http.port}/api/agents"
        async with aiohttp.ClientSession(headers={"X-Hagent-UI": "1"}) as session:
            async with session.get(base) as resp:
                assert resp.status == 200
                body = await resp.json()
            assert [a["id"] for a in body["agents"]] == [good]
            assert [a["id"] for a in body["unsupported"]] == [bad]
            # Its trigger stays until the delete.
            items = await ctx.db.run(
                lambda c: scheduler_store.list_items(c, agent_id=bad)
            )
            assert len(items) == 1
            async with session.delete(f"{base}/{bad}") as resp:
                assert resp.status == 200
        for _ in polls():
            if not await ctx.db.run(
                lambda c: scheduler_store.list_items(c, agent_id=bad)
            ):
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("the trigger of the deleted agent stays")
    finally:
        await app.stop()


# ---------------------------------------------------------- the machine


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async for item in _env(tmp_path, available=True):
        yield item


async def test_the_machine_of_a_bad_agent_stays_and_stops(env: Env) -> None:
    """The app does not know what the agent may do, so its machine is off. No
    step removes the machine: only a delete of the agent does."""
    agent = await env.h.agent(kind="machine", name="Bad")
    await env.machine.converge(agent.id)
    assert _status(env, agent.id) == "Running"
    text: Any = await env.h.db.run(
        lambda c: c.execute(
            "SELECT definition FROM agent_versions WHERE agent_id = ?", (agent.id,)
        ).fetchone()[0]
    )
    await env.h.db.run(lambda c: spoil(c, agent.id, BROKEN["rule"]))
    await env.restart_machine()
    await wait_until(lambda: _status(env, agent.id) == "Stopped")
    await env.machine.converge(agent.id, updated=True)
    assert _status(env, agent.id) == "Stopped"
    # It loads again: the machine runs.
    await env.h.db.run(lambda c: spoil(c, agent.id, text))
    await env.machine.converge(agent.id)
    assert _status(env, agent.id) == "Running"
    await env.h.db.run(lambda c: spoil(c, agent.id, BROKEN["rule"]))
    await env.h.agents.delete(agent.id)
    await env.machine.converge(agent.id)
    assert _status(env, agent.id) is None
