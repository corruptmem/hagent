"""TASK-66.17: a code agent has no private store and no analysis workspace.

Design-code-first section 18: ``knowledge/`` in the tree replaces the
private store, and ``workspace/`` in the tree replaces the analysis
workspace. Pipeline agents keep both.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.agents import store as agent_store
from hagent_app.agents.component import AgentsComponent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import CodeAgentsOffError, DefinitionInvalidError
from hagent_app.agents.store import get_agent, retire_code_private_stores
from hagent_app.code.calls import CodeCalls
from hagent_app.code.conversation import allowed_tools
from hagent_app.http import ChangeEvents, HttpServer
from hagent_app.storage import transaction
from hagent_app.tools import ToolContext
from hagent_app.tools.executor import CODE_TOOL_NAMES
from hagent_app.workspace import Workspaces
from hagent_app.workspace.component import WorkspacesComponent
from hagent_app.workspace.output import OUTPUT_FILE_RETIRED
from helpers.legacy import with_legacy_private_store
from helpers.tools import Harness, harness

if TYPE_CHECKING:
    from hagent_app.app import AppContext

START = "2026-11-01T00:00:00Z"


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        value.agents._code_agents = lambda: True
        yield value


def _stores_of(conn: sqlite3.Connection, agent_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, private FROM knowledge_stores WHERE owner_agent_id = ?",
        (agent_id,),
    ).fetchall()


async def _set(h: Harness, agent: Agent, **changes: Any) -> Agent:
    data = agent.definition.to_data()
    data.update(changes)
    return await h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))


# ------------------------------------------------------- AC1, AC2: create


async def test_a_new_code_agent_has_no_private_store(h: Harness) -> None:
    agent = await h.agent(kind="code")
    assert agent.private_store is None
    assert agent.definition.knowledge == ()
    assert await h.db.run(lambda c: _stores_of(c, agent.id)) == []


async def test_a_new_pipeline_agent_keeps_its_private_store(h: Harness) -> None:
    agent = await h.agent()
    assert agent.private_store is not None
    [attachment] = agent.definition.knowledge
    assert attachment.store_id == agent.private_store.id
    assert attachment.access == "read_write"
    [row] = await h.db.run(lambda c: _stores_of(c, agent.id))
    assert row["private"] == 1


async def test_with_code_agents_off_a_pipeline_agent_is_unchanged(
    tmp_path: Path,
) -> None:
    async with harness(tmp_path) as off:
        off.agents._code_agents = lambda: False
        with pytest.raises(CodeAgentsOffError):
            await off.agent(kind="code")
        agent = await off.agent()
        assert agent.private_store is not None
        assert [a.store_id for a in agent.definition.knowledge] == [
            agent.private_store.id
        ]
        # The start-up migration does nothing with the setting off.
        assert await off.agents.retire_code_private_stores() == []


async def test_with_code_agents_off_the_migration_keeps_a_legacy_store(
    tmp_path: Path,
) -> None:
    async with harness(tmp_path) as off:
        off.agents._code_agents = lambda: True
        legacy = await with_legacy_private_store(off.db, await off.agent(kind="code"))
        assert legacy.private_store is not None
        store_id = legacy.private_store.id
        off.agents._code_agents = lambda: False
        assert await off.agents.retire_code_private_stores() == []
        after = await off.agents.get(legacy.id)
        assert after.version == legacy.version
        assert after.private_store == legacy.private_store
        row = await off.db.run(lambda c: _store_row(c, store_id))
        assert row is not None
        assert (row["private"], row["owner_agent_id"]) == (1, legacy.id)


async def test_a_code_agent_attaches_shared_stores_under_the_store_checks(
    h: Harness,
) -> None:
    other = await h.agent(name="Other")
    assert other.private_store is not None
    agent = await h.agent(kind="code")
    shared = [{"store_id": other.private_store.id, "access": "read"}]
    agent = await _set(h, agent, knowledge=shared)
    assert [a.store_id for a in agent.definition.knowledge] == [other.private_store.id]
    with pytest.raises(DefinitionInvalidError) as err:
        await _set(h, agent, knowledge=[{"store_id": "f" * 32, "access": "read"}])
    assert err.value.details[0]["type"] == "store_not_found"


async def test_a_copy_of_an_old_code_agent_does_not_attach_its_private_store(
    h: Harness,
) -> None:
    source = await with_legacy_private_store(h.db, await h.agent(kind="code"))
    assert source.private_store is not None
    copy = await h.agents.copy(source.id, "Copy")
    assert copy.private_store is None
    assert copy.definition.knowledge == ()
    # The source keeps its store.
    source = await h.agents.get(source.id)
    assert source.private_store is not None


async def test_an_old_code_agent_keeps_its_store_on_edit(h: Harness) -> None:
    agent = await with_legacy_private_store(h.db, await h.agent(kind="code"))
    assert agent.private_store is not None
    agent = await _set(h, agent, instructions="New text.")
    assert agent.private_store is not None
    with pytest.raises(DefinitionInvalidError) as err:
        await _set(h, agent, knowledge=[])
    assert err.value.details[0]["type"] == "private_store_missing"


# --------------------------------------------- AC3: no analysis workspace


def _history(output_file: str) -> dict[str, Any]:
    return {"entity_ids": ["light.hall"], "start": START, "output_file": output_file}


async def _reader(h: Harness, **changes: Any) -> tuple[Agent, str]:
    """A code agent with the workspace group on and a store to read."""
    other = await h.agent(name="Other")
    assert other.private_store is not None
    store_id = other.private_store.id
    h.knowledge.contents[store_id, "data.csv"] = {"text": "a,b\n1,2\n"}
    agent = await h.agent(
        kind="code",
        tools__workspace=True,
        tools__ha={"level": "read", "scope": {"all": True}},
        knowledge=[{"store_id": store_id, "access": "read"}],
        **changes,
    )
    return agent, store_id


@pytest.mark.parametrize("mode", ["live", "shadow"])
@pytest.mark.parametrize("origin", ["conversation", "code"])
async def test_an_output_file_of_a_code_agent_never_reaches_the_workspace(
    h: Harness, mode: str, origin: str
) -> None:
    agent, store_id = await _reader(h, mode=mode)
    calls = {
        "knowledge.read": {
            "store_id": store_id,
            "path": "data.csv",
            "output_file": "knowledge/data.csv",
        },
        "ha.get_history": _history("state/params.json"),
    }
    h.reset()
    for tool, args in calls.items():
        if origin == "code":
            code = CodeCalls(h.executor.for_code(), agent, "inv-1", "event")
            result = await code.run(tool, args)
        else:
            result = await h.call(agent, tool, args)
        assert not result.ok
        assert result.error_code == OUTPUT_FILE_RETIRED
        assert result.error is not None
        assert "write_file" in result.error
        assert "hagent.files.write_atomic" in result.error
    assert h.workspace_files() == []
    assert h.ha.ha_commands() == []
    assert h.knowledge.calls == []


async def test_a_code_agent_reads_without_an_output_file(h: Harness) -> None:
    agent, store_id = await _reader(h)
    result = await h.call(
        agent, "knowledge.read", {"store_id": store_id, "path": "data.csv"}
    )
    assert result.ok, result.error
    assert h.workspace_files() == []


async def test_the_workspace_tools_refuse_a_code_agent(h: Harness) -> None:
    """The second guard: ``workspace_of`` refuses a code agent."""
    agent, _store_id = await _reader(h)
    result = await h.call(agent, "workspace.list", {})
    assert not result.ok
    assert result.error_code == "unavailable"
    assert h.workspace_files() == []


async def test_a_pipeline_agent_still_writes_an_output_file(h: Harness) -> None:
    agent = await h.agent(
        tools__workspace=True, tools__ha={"level": "read", "scope": {"all": True}}
    )
    result = await h.call(agent, "ha.get_history", _history("h.csv"))
    assert result.ok, result.error
    assert result.data["written"] is True
    assert h.workspace_files() == [f"{agent.id}/h.csv"]


async def test_no_memory_or_workspace_tool_is_offered_to_a_code_agent(
    h: Harness,
) -> None:
    agent = await h.agent(kind="code", tools__workspace=True, tools__sandbox=True)
    assert agent.definition.tools.memory
    names = allowed_tools(h.executor, agent, ())
    retired = ("memory.", "workspace.", "sandbox.")
    assert names
    assert not [n for n in names if n.startswith(retired)]
    assert not [n for n in CODE_TOOL_NAMES if n.startswith(retired)]
    # The executor for code knows none of them either.
    ctx = ToolContext(agent, invocation_id="inv-1", origin="code")
    result = await h.executor.for_code().execute(ctx, "memory.search", {"query": "x"})
    assert result.error_code == "unknown_tool"


# --------------------------------------- the migration of the old stores


def _slug(name: str) -> str:
    return name.lower().replace(" ", "_")


def _put_item(conn: sqlite3.Connection, store_id: str) -> None:
    with transaction(conn):
        conn.execute(
            "INSERT INTO knowledge_items (store_id, path, kind, version, content, "
            "size, created_at, updated_at) VALUES (?, 'm.md', 'file', 1, 'x', 1, "
            "'2026-01-01', '2026-01-01')",
            (store_id,),
        )


def _store_row(conn: sqlite3.Connection, store_id: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT private, owner_agent_id, name, description FROM knowledge_stores "
        "WHERE id = ?",
        (store_id,),
    ).fetchone()
    return row


async def test_the_migration_deletes_an_empty_private_store(h: Harness) -> None:
    agent = await with_legacy_private_store(h.db, await h.agent(kind="code"))
    assert agent.private_store is not None
    store_id, version = agent.private_store.id, agent.version
    pipeline = await h.agent(name="Pipeline")
    [done] = await h.agents.retire_code_private_stores()
    assert (done.agent_id, done.store_id, done.action) == (
        agent.id,
        store_id,
        "deleted",
    )
    after = await h.agents.get(agent.id)
    assert after.private_store is None
    assert after.definition.knowledge == ()
    assert after.version == version + 1
    assert await h.db.run(lambda c: _store_row(c, store_id)) is None
    # A pipeline agent keeps its store.
    assert (await h.agents.get(pipeline.id)) == pipeline
    # A second run finds nothing to do.
    assert await h.agents.retire_code_private_stores() == []


async def test_the_migration_keeps_a_store_with_data_read_only(h: Harness) -> None:
    agent = await with_legacy_private_store(h.db, await h.agent(kind="code"))
    assert agent.private_store is not None
    store_id = agent.private_store.id
    await h.db.run(lambda c: _put_item(c, store_id))
    [done] = await h.agents.retire_code_private_stores()
    assert done.action == "kept"
    after = await h.agents.get(agent.id)
    assert after.private_store is None
    [attachment] = after.definition.knowledge
    assert (attachment.store_id, attachment.access) == (store_id, "read")
    row = await h.db.run(lambda c: _store_row(c, store_id))
    assert row is not None
    assert (row["private"], row["owner_agent_id"]) == (0, None)
    # A shared store has no "private" in its name or description.
    assert row["name"] == f"{_slug(agent.name)}_notes"
    assert "private" not in row["description"].lower()
    assert agent.name in row["description"]
    assert await h.agents.retire_code_private_stores() == []


async def test_the_migration_gives_a_kept_store_a_free_name(h: Harness) -> None:
    agent = await with_legacy_private_store(h.db, await h.agent(kind="code"))
    assert agent.private_store is not None
    store_id = agent.private_store.id
    await h.db.run(lambda c: _put_item(c, store_id))
    taken = f"{_slug(agent.name)}_notes"

    def take_name(conn: sqlite3.Connection) -> None:
        with transaction(conn):
            conn.execute(
                "INSERT INTO knowledge_stores (id, name, description, private, "
                "created_at) VALUES (?, ?, '', 0, ?)",
                ("e" * 32, taken, START),
            )

    await h.db.run(take_name)
    [done] = await h.agents.retire_code_private_stores()
    assert done.action == "kept"
    row = await h.db.run(lambda c: _store_row(c, store_id))
    assert row is not None
    assert row["name"] == f"{taken}_2"


async def test_the_migration_keeps_an_empty_store_that_another_agent_attaches(
    h: Harness,
) -> None:
    agent = await with_legacy_private_store(h.db, await h.agent(kind="code"))
    assert agent.private_store is not None
    store_id = agent.private_store.id
    reader = await h.agent(name="Reader")
    reader = await _set(
        h,
        reader,
        knowledge=[
            *(a.model_dump(mode="json") for a in reader.definition.knowledge),
            {"store_id": store_id, "access": "read"},
        ],
    )
    [done] = await h.agents.retire_code_private_stores()
    assert done.action == "kept"
    assert await h.db.run(lambda c: _store_row(c, store_id)) is not None
    assert (await h.agents.get(reader.id)).definition == reader.definition


async def test_the_migration_changes_nothing_for_a_code_agent_with_no_store(
    h: Harness,
) -> None:
    """The store function changes nothing for an agent with no store."""
    agent = await h.agent(kind="code")
    assert await h.db.run(retire_code_private_stores) == []
    assert await h.db.run(lambda c: get_agent(c, agent.id)) == agent


async def test_a_failure_of_the_migration_does_not_stop_the_start(
    h: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    legacy = await with_legacy_private_store(h.db, await h.agent(kind="code"))

    def fail(conn: sqlite3.Connection) -> list[Any]:
        msg = "a bad row"
        raise ValueError(msg)

    monkeypatch.setattr(agent_store, "retire_code_private_stores", fail)
    component = AgentsComponent(ChangeEvents(), code_agents=lambda: True)
    with caplog.at_level(logging.ERROR, logger="hagent_app.agents.component"):
        await component.start(cast("AppContext", SimpleNamespace(db=h.db)))
    assert "migration of the private stores" in caplog.text
    # The app started: the service works, and the store is still there.
    assert (await component.service().get(legacy.id)) == legacy


# ------------------------------------------------- the workspace delete


async def test_the_workspace_delete_removes_the_folder_of_a_code_agent(
    h: Harness, tmp_path: Path
) -> None:
    code_agent = await h.agent(kind="code")
    pipeline = await h.agent(name="Pipeline")
    events = ChangeEvents()
    component = WorkspacesComponent(events, default_quota_mb=lambda: 2)
    workspaces = Workspaces(tmp_path / "w", component.default_quota_mb)
    component.handle.workspaces = workspaces
    component._reader = h.agents.reader
    # Files from before TASK-66.17.
    for agent in (code_agent, pipeline):
        await workspaces.get(agent.id).write_bytes("knowledge/m.md", b"x")
    server = HttpServer()
    server.add_routes(component.routes())
    async with TestClient(TestServer(server.make_app())) as client:
        response = await client.delete(f"/api/agents/{code_agent.id}/workspace")
        assert response.status == 200
        assert await response.json() == {
            "cleared": True,
            "entries": 1,
            "folder_removed": True,
        }
        assert not (workspaces.base / code_agent.id).exists()
        # A read then finds an empty workspace, not an error.
        listing = await client.get(f"/api/agents/{code_agent.id}/workspace")
        assert listing.status == 200
        assert (await listing.json())["files"] == []
        response = await client.delete(f"/api/agents/{pipeline.id}/workspace")
        assert await response.json() == {"cleared": True, "entries": 1}
        assert (workspaces.base / pipeline.id).is_dir()
