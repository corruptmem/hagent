"""A code agent with a private store, as the app made it before TASK-66.17.

Since TASK-66.17 the app makes no private store for a code agent
(design-code-first section 18). Older code agents can still have one, so
the tests of the shadow and scope rules of a private store use this helper.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime

from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.store import get_agent, update_agent
from hagent_app.storage import Database, transaction


def _insert(conn: sqlite3.Connection, agent: Agent) -> str:
    store_id = uuid.uuid4().hex
    with transaction(conn):
        conn.execute(
            "INSERT INTO knowledge_stores (id, name, description, owner_agent_id, "
            "private, created_at) VALUES (?, ?, ?, ?, 1, ?)",
            (
                store_id,
                f"legacy_{store_id[:8]}_private",
                "A private store of a code agent from before TASK-66.17.",
                agent.id,
                datetime.now(UTC).isoformat(),
            ),
        )
    return store_id


async def with_legacy_private_store(db: Database, agent: Agent) -> Agent:
    """Give the code agent a private store and attach it first, read_write."""

    def run(conn: sqlite3.Connection) -> Agent:
        store_id = _insert(conn, agent)
        data = agent.definition.to_data()
        data["knowledge"] = [
            {"store_id": store_id, "access": "read_write", "inject_main": True},
            *(a.model_dump(mode="json") for a in agent.definition.knowledge),
        ]
        changed = AgentDefinition.from_json(json.dumps(data))
        update_agent(conn, agent.id, changed)
        return get_agent(conn, agent.id)

    return await db.run(run)
