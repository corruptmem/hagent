"""Helpers for the agents tests."""

from __future__ import annotations

import copy
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from hagent_app.agents.definition import AgentDefinition


def definition(**changes: Any) -> dict[str, Any]:
    """A valid definition as JSON data, with changes applied.

    A key uses ``__`` to name a nested field, for example
    ``tools__ha__level="read"``. The kind is ``code``: TASK-255.3 removed
    the pipeline harness, the kind of a definition with no kind.
    """
    data: dict[str, Any] = {
        "kind": "code",
        "name": "Heating",
        "instructions": "Keep the rooms warm.",
        "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
    }
    data = copy.deepcopy(data)
    for key, value in changes.items():
        target = data
        *parents, last = key.split("__")
        for part in parents:
            target = target.setdefault(part, {})
        target[last] = value
    return data


@dataclass(frozen=True, slots=True)
class OldAgent:
    """The ID and the version of an agent that ``old_agent`` inserted."""

    id: str
    version: int = 1


def old_agent(conn: sqlite3.Connection, definition: AgentDefinition) -> OldAgent:
    """Insert an agent and its version 1 with plain SQL, for a test of a
    migration on an old schema.

    ``store.create_agent`` reads the agent back with the columns of the
    latest schema, so it fails before the last migration. This helper writes
    only the columns that each schema since migration 1300 has. It adds no
    private store.
    """
    agent_id, now = uuid.uuid4().hex, datetime.now(UTC).isoformat()
    with conn:
        conn.execute(
            "INSERT INTO agents (id, name, enabled, current_version, created_at, "
            "updated_at) VALUES (?, ?, 1, 1, ?, ?)",
            (agent_id, definition.name, now, now),
        )
        conn.execute(
            "INSERT INTO agent_versions (agent_id, version, definition, change, "
            "created_at) VALUES (?, 1, ?, 'create', ?)",
            (agent_id, definition.to_json(), now),
        )
    return OldAgent(agent_id)
