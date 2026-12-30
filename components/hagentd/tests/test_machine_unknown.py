"""TASK-292.8: a machine that the database does not know. The app stops it and
names it. It never deletes one by itself: a person deletes or adopts it."""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents.definition import AgentDefinition
from hagent_app.http.server import _error_middleware
from hagent_app.machine.component import MachineComponent
from hagent_app.machine.lifecycle import MachineError
from hagent_app.machine.versions import snapshot_name
from hagent_app.storage import Database
from helpers.fake_incus import FakeIncus
from helpers.wait import wait_until
from test_machine_harness import Env, _status
from test_machine_harness import env as env  # noqa: PLC0414 - the fixture

KEY = "user.hagent.installation_id"
OWN = "test-installation"
OTHER = "another-installation"


def _fake(env: Env) -> FakeIncus:
    assert env.fake is not None
    return env.fake


async def _reaches(env: Env, agent_id: str, status: str) -> None:
    await wait_until(lambda: _status(env, agent_id) == status)


def _name(agent_id: str) -> str:
    return f"hagent-{agent_id}"


async def _machines(env: Env, count: int) -> list[str]:
    """Running machines with one version each."""
    found = [(await env.h.agent(kind="machine")).id for _ in range(count)]
    for agent_id in found:
        await _reaches(env, agent_id, "Running")
    await wait_until(lambda: not env.router._changes)
    assert env.machine.versions is not None
    for agent_id in found:
        await env.machine.versions.save(agent_id, "agent", "work")
    return found


async def _settled(env: Env) -> None:
    """The work of the app start ended."""
    task = next(t for t in env.machine._tasks if t.get_name() == "machine-reconcile")
    await wait_until(task.done)
    assert task.exception() is None


async def _restart(env: Env, db: Database | None = None, own: str = OWN) -> None:
    ctx = env.ctx
    env.ctx = replace(ctx, db=db or ctx.db, installation_id=own)
    await env.restart_machine()
    await _settled(env)


@asynccontextmanager
async def _client(env: Env) -> AsyncIterator[TestClient[Any, Any]]:
    app = web.Application(middlewares=[_error_middleware])
    agents = SimpleNamespace(service=lambda: env.h.agents)
    app.add_routes(env.machine.unknown_api(cast("Any", agents)).routes())
    async with TestClient(TestServer(app)) as client:
        yield client


async def _listed(env: Env) -> dict[str, dict[str, Any]]:
    async with _client(env) as client:
        response = await client.get("/api/machine/unknown")
        assert response.status == 200
        data = await response.json()
    assert data["available"] is True
    return {m["name"]: m for m in data["machines"]}


@pytest.fixture
async def empty(tmp_path: Path) -> AsyncIterator[Database]:
    db = await Database.open(tmp_path / "empty.sqlite")
    try:
        yield db
    finally:
        await db.close()


# ------------------------------------------------------------- the app start


@pytest.mark.parametrize("marked", [OWN, None])
async def test_a_start_with_an_empty_database_stops_and_names_each_machine(
    env: Env,
    empty: Database,
    caplog: pytest.LogCaptureFixture,
    marked: str | None,
) -> None:
    """The machines have the ID of this install (an older export) or no ID (an
    older app made them)."""
    fake = _fake(env)
    agents = await _machines(env, 3)
    if marked is None:
        for agent_id in agents:
            fake.instances[_name(agent_id)]["config"].pop(KEY, None)
    snaps = copy.deepcopy(fake.snaps)
    with caplog.at_level(logging.WARNING):
        await _restart(env, empty)
    try:
        assert {_status(env, a) for a in agents} == {"Stopped"}
        assert fake.snaps == snaps
        for agent_id in agents:
            assert _name(agent_id) in caplog.text
        listed = await _listed(env)
        assert set(listed) == {_name(a) for a in agents}
        assert {m["reason"] for m in listed.values()} == {"no_agent"}
        assert {m["state"] for m in listed.values()} == {"stopped"}
        assert {m["versions"] for m in listed.values()} == {1}
    finally:
        await env.machine.stop()


async def test_a_machine_of_another_installation_never_changes(
    env: Env, empty: Database
) -> None:
    fake = _fake(env)
    (agent_id,) = await _machines(env, 1)
    fake.instances[_name(agent_id)]["config"][KEY] = OTHER
    before = copy.deepcopy(fake.instances)
    snaps = copy.deepcopy(fake.snaps)
    fake.requests.clear()
    await _restart(env, empty)
    try:
        assert fake.writes() == []
        assert (fake.instances, fake.snaps) == (before, snaps)
        found = (await _listed(env))[_name(agent_id)]
        assert (found["reason"], found["state"]) == ("other_installation", "running")
        # The maintenance mode of this install does not stop it and does not
        # wait for it.
        assert await env.machine.instances() == {}
    finally:
        await env.machine.stop()


async def test_a_known_agent_never_changes_a_machine_of_another_installation(
    env: Env,
) -> None:
    fake = _fake(env)
    (agent_id,) = await _machines(env, 1)
    fake.instances[_name(agent_id)]["config"][KEY] = OTHER
    before = copy.deepcopy(fake.instances)
    fake.requests.clear()
    await _restart(env)
    machines = env.machine._machines()
    for call in (
        env.machine.ensure(agent_id),
        env.machine.halt(agent_id),
        machines.stop(agent_id),
        machines.remove(agent_id),
        machines.snapshot(agent_id, snapshot_name("agent", datetime.now(UTC))),
    ):
        with pytest.raises(MachineError, match="another installation"):
            await call
    await env.h.agents.set_enabled(agent_id, False)
    await env.h.agents.delete(agent_id)
    await wait_until(lambda: not env.router._changes)
    assert fake.writes() == []
    assert fake.instances == before


async def test_the_files_of_a_machine_of_another_installation_stay(env: Env) -> None:
    """The two installs can use the same folder of the machines."""
    (agent_id,) = await _machines(env, 1)
    folder = Path(env.machine._machines().paths(agent_id).meta_dir)
    assert (folder / "brief.md").exists()

    def files() -> dict[str, bytes]:
        return {
            str(p.relative_to(folder)): p.read_bytes()
            for p in folder.rglob("*")
            if p.is_file()
        }

    before = files()
    await _restart(env, own=OTHER)
    agent = await env.h.agents.get(agent_id)
    data = agent.definition.to_data()
    data["operator_instructions"] = "Other instructions"
    await env.h.agents.update(
        agent_id, AgentDefinition.from_json(json.dumps(data)), base_version=None
    )
    await wait_until(lambda: not env.router._changes)
    await env.machine.check_metadata()
    with pytest.raises(MachineError, match="another installation"):
        await env.machine.ensure(agent_id)
    assert files() == before
    # An app that cannot ask Incus also writes nothing.
    await _restart(env)
    old = files()
    data["operator_instructions"] = "Third instructions"
    _fake(env).instance_error = True
    await env.h.agents.update(
        agent_id, AgentDefinition.from_json(json.dumps(data)), base_version=None
    )
    await wait_until(lambda: not env.router._changes)
    await env.machine.check_metadata()
    assert files() == old
    _fake(env).instance_error = False
    await env.machine.check_metadata()
    assert b"Third instructions" in files()["brief.md"]


async def test_an_update_gives_the_known_machines_the_id_and_goes_on(
    env: Env,
) -> None:
    fake = _fake(env)
    on, off = await _machines(env, 2)
    await env.h.agents.set_enabled(off, False)
    await wait_until(lambda: _status(env, off) == "Stopped")
    for agent_id in (on, off):
        assert fake.instances[_name(agent_id)]["config"].pop(KEY) == OWN
    started = fake.instances[_name(on)]["last_used_at"]
    await _restart(env)
    for agent_id in (on, off):
        assert fake.instances[_name(agent_id)]["config"][KEY] == OWN
    assert fake.instances[_name(on)]["last_used_at"] == started
    assert (_status(env, on), _status(env, off)) == ("Running", "Stopped")
    assert await _listed(env) == {}


async def test_the_start_deletes_the_machine_of_a_deleted_agent(env: Env) -> None:
    """Only the delete of a person, which the database keeps, removes a
    machine."""
    kept, gone = await _machines(env, 2)
    await env.machine.stop()
    await env.h.agents.delete(gone)
    await env.restart_machine()
    await _settled(env)
    assert _status(env, gone) is None
    assert _status(env, kept) == "Running"


async def test_the_upkeep_keeps_the_versions_of_an_unknown_machine(
    env: Env, empty: Database
) -> None:
    fake = _fake(env)
    (agent_id,) = await _machines(env, 1)
    old = snapshot_name("before_revert", datetime.now(UTC) - timedelta(days=90))
    fake.snaps[_name(agent_id)].append(
        {"name": old, "size": 1, "created_at": "", "config": {}, "devices": {}}
    )
    await _restart(env, empty)
    try:
        await env.machine.check_versions()
        assert old in {s["name"] for s in fake.snaps[_name(agent_id)]}
    finally:
        await env.machine.stop()


# ----------------------------------------------------- delete and adopt


async def test_a_person_deletes_an_unknown_machine(env: Env, empty: Database) -> None:
    fake = _fake(env)
    one, two = await _machines(env, 2)
    known = env.ctx.db
    await _restart(env, empty)
    try:
        async with _client(env) as client:
            response = await client.delete(f"/api/machine/unknown/{_name(one)}")
            assert response.status == 200
            assert set(fake.instances) == {_name(two)}
            assert _name(one) not in fake.snaps
            again = await client.delete(f"/api/machine/unknown/{_name(one)}")
            assert again.status == 404
        assert not (env.root / "channels" / _name(one)).exists()
        assert not (env.root / "meta" / _name(one)).exists()
    finally:
        await env.machine.stop()
    # The machine of an agent is not unknown: this route never deletes it.
    await _restart(env, known)
    async with _client(env) as client:
        response = await client.delete(f"/api/machine/unknown/{_name(two)}")
        assert response.status == 404
    assert _name(two) in fake.instances


@pytest.mark.parametrize("mark", [OWN, OTHER, None])
async def test_a_person_adopts_an_unknown_machine(env: Env, mark: str | None) -> None:
    fake = _fake(env)
    (agent_id,) = await _machines(env, 1)
    snaps = copy.deepcopy(fake.snaps)
    # The database has no row of the agent: an older export.
    await env.machine.stop()

    def forget(conn: Any) -> None:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("DELETE FROM agent_versions WHERE agent_id = ?", (agent_id,))
        conn.execute("DELETE FROM machine_versions WHERE agent_id = ?", (agent_id,))
        conn.execute("DELETE FROM agents WHERE id = ?", (agent_id,))
        conn.execute("PRAGMA foreign_keys = ON")

    await env.h.db.run(forget)
    config = fake.instances[_name(agent_id)]["config"]
    config.pop(KEY)
    if mark is not None:
        config[KEY] = mark
    await _restart(env)
    async with _client(env) as client:
        path = f"/api/machine/unknown/{_name(agent_id)}/adopt"
        assert (await client.post(path, json={})).status == 400
        response = await client.post(path, json={"name": "Found again"})
        assert response.status == 201, await response.text()
        assert await response.json() == {"agent_id": agent_id, "name": "Found again"}
    await wait_until(lambda: not env.router._changes)
    agent = await env.h.agents.get(agent_id)
    # The person looks at the new definition first: it gives no HA access.
    assert (agent.name, agent.enabled) == ("Found again", False)
    scope = agent.definition.tools.ha
    assert not (scope.read.all or scope.control.all or scope.services.any_)
    assert not agent.definition.machine.egress
    assert _status(env, agent_id) == "Stopped"
    assert fake.instances[_name(agent_id)]["config"][KEY] == OWN
    assert await _listed(env) == {}
    await env.h.agents.set_enabled(agent_id, True)
    await wait_until(lambda: _status(env, agent_id) == "Running")
    assert fake.snaps == snaps


async def test_adopt_gives_the_machine_back_to_an_agent_that_exists(env: Env) -> None:
    fake = _fake(env)
    (agent_id,) = await _machines(env, 1)
    fake.instances[_name(agent_id)]["config"][KEY] = OTHER
    await _restart(env)
    name = (await env.h.agents.get(agent_id)).name
    assert (await _listed(env))[_name(agent_id)]["agent"] == name
    async with _client(env) as client:
        # Delete the agent first: its new machine would come at once.
        refused = await client.delete(f"/api/machine/unknown/{_name(agent_id)}")
        assert refused.status == 409
        response = await client.post(
            f"/api/machine/unknown/{_name(agent_id)}/adopt", json={}
        )
        assert response.status == 200, await response.text()
    assert fake.instances[_name(agent_id)]["config"][KEY] == OWN
    await env.machine.ensure(agent_id)
    assert _status(env, agent_id) == "Running"


async def test_a_machine_with_another_name_cannot_be_adopted(
    env: Env, empty: Database
) -> None:
    fake = _fake(env)
    (agent_id,) = await _machines(env, 1)
    data = fake.instances.pop(_name(agent_id))
    fake.instances["hagent-renamed"] = {**data, "name": "hagent-renamed"}
    # hagent writes only to a machine with its own prefix.
    fake.instances["elsewhere"] = {**copy.deepcopy(data), "name": "elsewhere"}
    await _restart(env, empty)
    try:
        assert fake.instances["hagent-renamed"]["status"] == "Stopped"
        assert fake.instances["elsewhere"]["status"] == "Running"
        listed = await _listed(env)
        assert [
            (listed[n]["adoptable"], listed[n]["deletable"])
            for n in ("hagent-renamed", "elsewhere")
        ] == [(False, True), (False, False)]
        async with _client(env) as client:
            path = "/api/machine/unknown"
            for name in ("hagent-renamed", "elsewhere"):
                response = await client.post(f"{path}/{name}/adopt", json={"name": "x"})
                assert response.status == 409
            assert (await client.delete(f"{path}/elsewhere")).status == 409
            assert (await client.delete(f"{path}/hagent-renamed")).status == 200
        assert set(fake.instances) == {"elsewhere"}
    finally:
        await env.machine.stop()


async def test_the_component_without_incus_lists_nothing(env: Env) -> None:
    machine = MachineComponent(env.router.harnesses)
    app = web.Application()
    app.add_routes(
        machine.unknown_api(
            cast("Any", SimpleNamespace(service=lambda: env.h.agents))
        ).routes()
    )
    async with TestClient(TestServer(app)) as client:
        response = await client.get("/api/machine/unknown")
        assert await response.json() == {"available": False, "machines": []}
