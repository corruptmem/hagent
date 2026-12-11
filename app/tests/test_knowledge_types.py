"""The agent type of a knowledge store (TASK-231.6).

An agent attaches, reads and writes only the stores of its own type. The
tests prove it for each path that writes a definition and for each tool
that takes a store ID: the call never reaches the store.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import store
from hagent_app.agents.models import Agent, DefinitionInvalidError
from hagent_app.knowledge.errors import KnowledgeError
from hagent_app.knowledge.service import KnowledgeService
from hagent_app.storage import connect, migrate
from hagent_app.tools.manage_change import ChangeRecord
from hagent_app.tools.stores import StoreError
from helpers.agents import definition
from helpers.knowledge import KnowledgeEnv, knowledge_env
from helpers.tools import harness
from test_manage_changes import Running, running

# The fixture of the running app.
app_fixture = running

STORES = {"pipeline": "a" * 32, "code": "b" * 32}


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn)
    for kind, store_id in STORES.items():
        conn.execute(
            "INSERT INTO knowledge_stores (id, name, agent_kind, created_at) "
            "VALUES (?, 'shared', ?, '2026-12-01')",
            (store_id, kind),
        )
    return conn


def _definition(kind: str, *stores: str, name: str = "One") -> Any:
    return store.parse_definition(
        json.dumps(
            definition(
                name=name,
                kind=kind,
                knowledge=[{"store_id": s, "access": "read"} for s in stores],
            )
        )
    )


def _with(agent: Agent, *stores: str) -> Any:
    data = agent.definition.to_data()
    data["knowledge"] += [{"store_id": s, "access": "read"} for s in stores]
    return store.parse_definition(json.dumps(data))


def _flip(conn: sqlite3.Connection, store_id: str, kind: str | None) -> None:
    """Change the type of a store behind the back of the app."""
    conn.execute(
        "UPDATE knowledge_stores SET agent_kind = ?, name = name || '-flip' "
        "WHERE id = ?",
        (kind, store_id),
    )


# ------------------------------------------------------- definition paths


@pytest.mark.parametrize(
    ("kind", "other"), [("pipeline", "code"), ("code", "pipeline")]
)
def test_a_new_definition_takes_stores_of_its_type_only(
    conn: sqlite3.Connection, kind: str, other: str
) -> None:
    agent = store.create_agent(conn, _definition(kind, STORES[kind]))
    for run in (
        lambda: store.create_agent(conn, _definition(kind, STORES[other], name="Two")),
        lambda: store.update_agent(conn, agent.id, _with(agent, STORES[other])),
        lambda: store.check_draft(conn, agent.id, _with(agent, STORES[other])),
    ):
        with pytest.raises(DefinitionInvalidError) as err:
            run()
        assert [d["type"] for d in err.value.details] == ["store_type"]
    assert len(store.list_agents(conn)) == 1
    assert store.get_agent(conn, agent.id).version == 1


@pytest.mark.parametrize("flipped", ["code", None])
def test_an_old_definition_cannot_bring_a_store_back(
    conn: sqlite3.Connection, flipped: str | None
) -> None:
    """A copy, a restore and a sub-agent take a definition from earlier. A
    store with no type fits no agent."""
    agent = store.create_agent(conn, _definition("pipeline", STORES["pipeline"]))
    own = agent.private_store
    assert own is not None
    plain = agent.definition.to_data()
    plain["knowledge"] = [
        k for k in plain["knowledge"] if k["store_id"] != STORES["pipeline"]
    ]
    store.update_agent(conn, agent.id, store.parse_definition(json.dumps(plain)))
    _flip(conn, STORES["pipeline"], flipped)
    child = _definition("pipeline", STORES["pipeline"], name="Child")
    paths: list[Callable[[], Any]] = [
        lambda: store.restore_version(conn, agent.id, 1),
        lambda: store.create_agent(conn, child, parent_agent_id=agent.id),
    ]
    for run in paths:
        with pytest.raises(DefinitionInvalidError) as err:
            run()
        assert "store_type" in {d["type"] for d in err.value.details}
    # A copy of an agent whose stored definition still names the store.
    conn.execute("UPDATE agents SET current_version = 1 WHERE id = ?", (agent.id,))
    with pytest.raises(DefinitionInvalidError) as err:
        store.copy_agent(conn, agent.id, "Copy")
    assert [d["type"] for d in err.value.details] == ["store_type"]


def test_a_machine_agent_takes_no_store(conn: sqlite3.Connection) -> None:
    with pytest.raises(DefinitionInvalidError) as err:
        store.create_agent(conn, _definition("machine", STORES["code"]))
    assert [d["type"] for d in err.value.details] == ["stores_not_supported"]


def test_the_private_store_has_the_type_of_its_agent(conn: sqlite3.Connection) -> None:
    agent = store.create_agent(conn, _definition("pipeline"))
    assert agent.private_store is not None
    [kind] = conn.execute(
        "SELECT agent_kind FROM knowledge_stores WHERE id = ?",
        (agent.private_store.id,),
    ).fetchone()
    assert kind == "pipeline"


# ------------------------------------------------------------ agent tools


@pytest.fixture
async def k(tmp_path: Path) -> AsyncIterator[KnowledgeEnv]:
    async with knowledge_env(tmp_path) as env:
        yield env


def _spy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record each call of the service that names one store or searches."""
    calls: list[str] = []
    for name in (
        "private_owner",
        "list_items",
        "list_folder",
        "read",
        "search",
        "search_stores",
        "write",
        "delete_file",
        "put_file",
        "file_state",
        "update_store",
        "store",
    ):

        async def spy(*_args: Any, _name: str = name, **_kw: Any) -> Any:
            calls.append(_name)

        monkeypatch.setattr(KnowledgeService, name, spy)
    return calls


@pytest.mark.parametrize("flipped", ["code", None])
async def test_no_knowledge_tool_reaches_a_store_of_another_type(
    k: KnowledgeEnv, monkeypatch: pytest.MonkeyPatch, flipped: str | None
) -> None:
    """A run can hold a definition from before a change of the type. The
    attachment check passes, and the store view refuses the call."""
    made = await k.service.create_store("shared", "", None, kind="pipeline")
    sid = made["id"]
    await k.service.put_file(sid, "MAIN.md", "secret", None)
    agent = await k.agent(
        "Reader", [{"store_id": sid, "access": "read_write", "inject_main": True}]
    )
    assert agent.private_store is not None
    await k.h.db.run(lambda c: _flip(c, sid, flipped))
    context = await k.component.turn_context(agent.definition)
    assert [s.store_id for s in context.stores] == [agent.private_store.id]
    assert "secret" not in context.text
    calls = _spy(monkeypatch)
    for tool, args in {
        "knowledge.list": {"store_id": sid},
        "knowledge.read": {"store_id": sid, "path": "MAIN.md"},
        "knowledge.search": {"query": "secret"},
        "knowledge.write": {
            "store_id": sid,
            "path": "x.md",
            "mode": "create",
            "content": "x",
        },
        "knowledge.delete": {"store_id": sid, "path": "MAIN.md"},
    }.items():
        result = await k.call(agent, tool, args)
        assert result.error_code == "store_type", (tool, result)
    assert calls == []
    # The list of the stores leaves it out.
    result = await k.call(agent, "knowledge.list", {})
    assert [s["id"] for s in result.data] == [agent.private_store.id]


async def test_save_to_store_uses_the_stores_of_the_agent_type(tmp_path: Path) -> None:
    async with harness(tmp_path) as h:
        agent = await h.agent(tools__workspace=True, tools__knowledge=True)
        assert agent.private_store is not None
        assert h.workspaces is not None
        await h.workspaces.for_agent(agent).write_bytes("r.md", b"text")
        result = await h.call(
            agent,
            "workspace.save_to_store",
            {"path": "r.md", "store_id": agent.private_store.id, "store_path": "r.md"},
        )
        assert result.ok, result
        assert h.knowledge.kinds == ["pipeline"]


# ----------------------------------------------------------- manage tools


async def test_the_manage_tools_reach_stores_of_the_callers_type_only(
    running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = running.knowledge.service()
    theirs = await service.create_store("theirs", "", None, kind="code")
    ours = await service.create_store("ours", "", None, kind="pipeline")
    for one in (theirs, ours):
        await service.put_file(one["id"], "a.md", "boiler facts", None)
    admin = await running.admin()
    listed = await running.call(admin, "manage.list_stores")
    assert {s["agent_kind"] for s in listed.data["items"]} == {"pipeline"}
    found = await running.call(admin, "manage.search_knowledge", {"query": "boiler"})
    hits = {h["store_id"] for h in found.data["items"]}
    assert ours["id"] in hits and theirs["id"] not in hits
    made = await running.call(admin, "manage.create_store", {"name": "theirs"})
    assert made.ok, made
    assert made.data["result"]["agent_kind"] == "pipeline"

    sid = theirs["id"]
    calls = _spy(monkeypatch)
    for tool, args in {
        "manage.list_items": {"store_id": sid},
        "manage.read_item": {"store_id": sid, "path": "a.md"},
        "manage.read_text": {"store_id": sid, "path": "a.md"},
        "manage.search_knowledge": {"query": "boiler", "store_ids": [sid]},
        "manage.update_store": {"store_id": sid, "description": "x"},
        "manage.write_file": {"store_id": sid, "path": "b.md", "content": "x"},
    }.items():
        result = await running.call(admin, tool, args)
        assert result.error_code == "store_type", (tool, result)
    assert calls == []


async def test_a_manage_change_checks_the_type_again_when_it_applies(
    running: Running,
) -> None:
    """The operator can change the type after the plan step."""
    service = running.knowledge.service()
    ours = await service.create_store("ours", "", None, kind="pipeline")
    update = await running.writer.plan_update_store(
        "pipeline", ours["id"], None, "new", None
    )
    write = await running.writer.plan_write_file(
        "pipeline", ours["id"], "a.md", "text", None
    )
    await service.update_store(ours["id"], kind="code")
    admin = await running.admin()
    for plan in (update, write):
        with pytest.raises(StoreError) as err:
            await running.writer.apply(plan, ChangeRecord(admin.id, "t"))
        assert err.value.code == "store_type"
    after = await service.store(ours["id"])
    assert (after["description"], after["files"]) == ("", 0)


async def test_a_manage_agent_cannot_attach_a_store_of_another_type(
    running: Running,
) -> None:
    theirs = await running.knowledge.service().create_store(
        "theirs", "", None, kind="code"
    )
    admin = await running.admin()
    other = await running.agent(name="Other")
    knowledge = [
        *other.definition.to_data()["knowledge"],
        {"store_id": theirs["id"], "access": "read"},
    ]
    result = await running.call(
        admin,
        "manage.update_agent",
        {
            "agent_id": other.id,
            "base_version": other.version,
            "changes": {"knowledge": knowledge},
        },
    )
    assert not result.ok
    assert "store_type" in str(result.error) or "not a store of" in str(result.error)
    assert (await running.agents.get(other.id)).version == other.version


# ---------------------------------------------------- the type of a store


async def test_the_operator_changes_the_type_of_a_free_store(k: KnowledgeEnv) -> None:
    made = await k.service.create_store("notes", "", None, kind="pipeline")
    await k.service.put_file(made["id"], "a.md", "text", None)
    changed = await k.service.update_store(made["id"], kind="code")
    assert (changed["agent_kind"], changed["files"]) == ("code", 1)
    agent = await k.agent("Coder", [{"store_id": made["id"]}], kind="code")
    with pytest.raises(KnowledgeError) as err:
        await k.service.update_store(made["id"], kind="pipeline")
    assert err.value.code == "store_in_use"
    assert err.value.details == {"agent_ids": [agent.id]}


async def test_the_type_change_keeps_its_rules(k: KnowledgeEnv) -> None:
    made = await k.service.create_store("notes", "", None, kind="pipeline")
    # A name is unique in its type only.
    await k.service.create_store("notes", "", None, kind="code")
    owner = await k.agent("Owner")
    assert owner.private_store is not None
    for store_id, kind, code in (
        (made["id"], "code", "name_conflict"),
        (made["id"], "machine", "stores_not_supported"),
        (owner.private_store.id, "code", "store_in_use"),
    ):
        with pytest.raises(KnowledgeError) as err:
            await k.service.update_store(store_id, kind=kind)
        assert err.value.code == code


async def test_the_store_routes_name_the_type(k: KnowledgeEnv) -> None:
    url = "/api/knowledge/stores"
    status, body = await k.request("POST", url, {"name": "n"})
    assert (status, body["error"]["code"]) == (400, "invalid_body")
    status, body = await k.request("POST", url, {"name": "n", "agent_kind": "machine"})
    assert (status, body["error"]["code"]) == (422, "stores_not_supported")
    for kind in ("code", "pipeline"):
        status, body = await k.request("POST", url, {"name": "n", "agent_kind": kind})
        assert (status, body["agent_kind"]) == (201, kind)
    _, body = await k.request("GET", url, params={"kind": "code"})
    assert [s["agent_kind"] for s in body["stores"]] == ["code"]
    # One search covers one type.
    status, body = await k.request("GET", "/api/knowledge/search", params={"q": "x"})
    assert (status, body["error"]["code"]) == (400, "kind_required")
    status, body = await k.request(
        "GET", "/api/knowledge/search", params={"q": "x", "kind": "code"}
    )
    assert status == 200
