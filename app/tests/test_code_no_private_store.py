"""TASK-66.17: a code agent has no private store and no analysis workspace.

Design-code-first section 18: ``knowledge/`` in the tree replaces the
private store, and ``workspace/`` in the tree replaces the analysis
workspace. TASK-255.3 removed the pipeline harness, the last harness with
a private store and an analysis workspace.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.code.calls import CodeCalls
from hagent_app.code.conversation import allowed_tools
from hagent_app.tools import ToolContext
from hagent_app.tools.executor import CODE_TOOL_NAMES
from hagent_app.workspace.output import OUTPUT_FILE_RETIRED
from helpers.tools import Harness, harness

if TYPE_CHECKING:
    pass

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


async def test_a_code_agent_attaches_shared_stores_under_the_store_checks(
    h: Harness,
) -> None:
    store_id = await h.store("code")
    agent = await h.agent(kind="code")
    shared = [{"store_id": store_id, "access": "read"}]
    agent = await _set(h, agent, knowledge=shared)
    assert [a.store_id for a in agent.definition.knowledge] == [store_id]
    with pytest.raises(DefinitionInvalidError) as err:
        await _set(h, agent, knowledge=[{"store_id": "f" * 32, "access": "read"}])
    assert err.value.details[0]["type"] == "store_not_found"


# --------------------------------------------- AC3: no analysis workspace


def _history(output_file: str) -> dict[str, Any]:
    return {"entity_ids": ["light.hall"], "start": START, "output_file": output_file}


async def _reader(h: Harness, **changes: Any) -> tuple[Agent, str]:
    """A code agent with the workspace group on and a store to read."""
    store_id = await h.store("code")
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
    assert h.ha.ha_commands() == []
    assert h.knowledge.calls == []


async def test_a_code_agent_reads_without_an_output_file(h: Harness) -> None:
    agent, store_id = await _reader(h)
    result = await h.call(
        agent, "knowledge.read", {"store_id": store_id, "path": "data.csv"}
    )
    assert result.ok, result.error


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
