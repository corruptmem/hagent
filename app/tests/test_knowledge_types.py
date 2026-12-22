"""The agent type of a knowledge store (TASK-231.6).

An agent attaches, reads and writes only the stores of its own type. The
tests prove it for each path that writes a definition and for each tool
that takes a store ID: the call never reaches the store.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import store
from hagent_app.agents.models import Agent, DefinitionInvalidError
from hagent_app.knowledge.service import KnowledgeService
from hagent_app.storage import connect, migrate
from helpers.agents import definition
from helpers.knowledge import KnowledgeEnv, knowledge_env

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


def test_a_machine_agent_takes_no_store(conn: sqlite3.Connection) -> None:
    with pytest.raises(DefinitionInvalidError) as err:
        store.create_agent(conn, _definition("machine", STORES["code"]))
    assert [d["type"] for d in err.value.details] == ["stores_not_supported"]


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


@pytest.mark.parametrize("flipped", ["pipeline", None])
async def test_no_knowledge_tool_reaches_a_store_of_another_type(
    k: KnowledgeEnv, monkeypatch: pytest.MonkeyPatch, flipped: str | None
) -> None:
    """A run can hold a definition from before a change of the type. The
    attachment check passes, and the store view refuses the call. The type
    ``pipeline`` is the type of the stores of the removed pipeline harness
    (TASK-255.3): a database can still hold them."""
    made = await k.service.create_store("shared", "", None, kind="machine")
    sid = made["id"]
    await k.service.put_file(sid, "MAIN.md", "secret", None)
    agent = await k.agent(
        "Reader", [{"store_id": sid, "access": "read_write", "inject_main": True}]
    )
    await k.h.db.run(lambda c: _flip(c, sid, flipped))
    context = await k.component.turn_context(agent.definition)
    assert [s.store_id for s in context.stores] == []
    assert "secret" not in context.text
    calls = _spy(monkeypatch)
    for tool, args in {
        "knowledge.list": {"store_id": sid},
        "knowledge.read": {"store_id": sid, "path": "MAIN.md"},
        "knowledge.search": {"query": "secret", "store_ids": [sid]},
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
    assert result.data == [] or result.error_code == "store_not_attached", result


# ----------------------------------------------------------- manage tools


# ---------------------------------------------------- the type of a store
