"""Runtime settings of a test code agent (TASK-82.2).

A code definition no longer holds the runtime settings: the agent sets them
in ``[runtime]`` of ``agent.toml``, and the app stores the checked values
in the last valid version (``code_declarations``). ``seed_runtime`` stores
such values for a test agent with no reload, so that each agent read of
the store has them at once.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from typing import Any

from hagent_app.agents import Agent
from hagent_app.agents.runtime import RUNTIME_KEY, AgentRuntime
from hagent_app.storage import Database


async def seed_runtime(db: Database, agent: Agent, values: dict[str, Any]) -> Agent:
    """Store ``values`` (runtime fields, for example
    ``{"on_failure": {...}}``) as the runtime of the last valid version.
    Return ``agent`` with them."""
    runtime = AgentRuntime.from_data(values)
    assert runtime.values == values, "a seed value does not pass its check"
    data = json.dumps({RUNTIME_KEY: runtime.to_data()})
    now = datetime.now(UTC).isoformat()

    def store(conn: Any) -> None:
        conn.execute(
            "INSERT INTO code_declarations (agent_id, sha256, data, applied_at) "
            "VALUES (?, 'seed', ?, ?) ON CONFLICT (agent_id) DO UPDATE SET "
            "data = excluded.data",
            (agent.id, data, now),
        )

    await db.run(store)
    return dataclasses.replace(agent, runtime=runtime)
