"""TASK-66.17: a code agent has no private store and no analysis workspace.

Design-code-first section 18: ``knowledge/`` in the tree replaces the
private store, and ``workspace/`` in the tree replaces the analysis
workspace. Pipeline agents keep both.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.code.calls import CodeCalls
from hagent_app.code.conversation import allowed_tools
from hagent_app.http import ChangeEvents, HttpServer
from hagent_app.tools import ToolContext
from hagent_app.tools.executor import CODE_TOOL_NAMES
from hagent_app.workspace import Workspaces
from hagent_app.workspace.component import WorkspacesComponent
from hagent_app.workspace.output import OUTPUT_FILE_RETIRED
from helpers.tools import Harness, harness

if TYPE_CHECKING:
    from hagent_app.app import AppContext

START = "2026-11-01T00:00:00Z"


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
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


async def test_the_start_removes_the_old_workspace_of_a_code_agent(
    h: Harness, tmp_path: Path
) -> None:
    """TASK-98: the start removes the folder that an earlier version made
    for a code agent. The folder of a pipeline agent and of a machine agent
    stays. The machine harness has no feature, as an agent of an unknown
    kind (a harness that did not register) has no feature (nit 98-2)."""
    code_agent = await h.agent(kind="code")
    pipeline = await h.agent(name="Pipeline")
    machine = await h.agent(name="Machine", kind="machine")
    base = tmp_path / "data" / "workspaces"
    kept = (pipeline, machine)
    for agent in (code_agent, *kept):
        (base / agent.id / "knowledge").mkdir(parents=True)
        (base / agent.id / "knowledge" / "m.md").write_text("x")
    component = WorkspacesComponent(ChangeEvents(), default_quota_mb=lambda: 2)
    ctx = SimpleNamespace(db=h.db, config=SimpleNamespace(data_dir=tmp_path / "data"))
    await component.start(cast("AppContext", ctx))
    try:
        assert not (base / code_agent.id).exists()
        for agent in kept:
            assert (base / agent.id / "knowledge" / "m.md").read_text() == "x"
        # A second start finds nothing to do.
        await component.stop()
        await component.start(cast("AppContext", ctx))
        assert (base / pipeline.id / "knowledge" / "m.md").is_file()
    finally:
        await component.stop()
