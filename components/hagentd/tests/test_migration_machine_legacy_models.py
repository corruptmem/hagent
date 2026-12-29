"""The way back over the migration of TASK-247: the older release needs a chat
model in each definition and refuses ``machine.effort_caps``."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import store
from hagent_app.agents.definition import AgentDefinition, ModelRef
from hagent_app.storage import connect, migrate
from helpers.agents import definition, old_agent
from helpers.migrations import before
from pydantic import BaseModel, ConfigDict

VERSION = 20261229173537
REVERT = (
    Path(__file__).resolve().parents[1]
    / "src/hagent_app/storage/revert/20261229173537_machine_legacy_models.sql"
)
CHAT = {"provider": "openrouter", "model": "vendor/some/model"}


class _OldModels(BaseModel):
    """The field ``models`` of the older release."""

    model_config = ConfigDict(extra="forbid", strict=True)

    chat: ModelRef


def _old_chat(text: str) -> dict[str, Any]:
    """The chat model of a stored definition. Raise for one that the older release
    refuses: it knows each other field, but not ``machine.effort_caps``."""
    data = json.loads(text)
    models = _OldModels.model_validate_json(json.dumps(data.pop("models")))
    assert "effort_caps" not in data.get("machine", {})
    AgentDefinition.model_validate_json(json.dumps(data))
    return models.chat.model_dump()


def _versions(conn: sqlite3.Connection, agent_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT definition FROM agent_versions WHERE agent_id = ? ORDER BY version",
        (agent_id,),
    )
    return [row["definition"] for row in rows]


def _pick(conn: sqlite3.Connection, agent_id: str, **chat: Any) -> None:
    """Pick a chat model as the older release did."""
    data = definition(name="Old", models={"chat": {**CHAT, **chat}})
    with conn:
        conn.execute(
            "UPDATE agent_versions SET definition = ? WHERE agent_id = ?",
            (json.dumps(data), agent_id),
        )


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    found = connect(tmp_path / "db.sqlite")
    migrate(found, before(tmp_path, VERSION))
    return found


def _old(conn: sqlite3.Connection) -> str:
    data = definition(name="Old", models={"chat": {**CHAT, "reasoning_effort": "low"}})
    return old_agent(conn, data).id


def test_the_older_release_can_read_each_agent_after_the_revert(
    conn: sqlite3.Connection,
) -> None:
    kept = _old(conn)
    migrate(conn)
    changed = store.parse_definition(
        json.dumps(
            definition(name="Old", machine__effort_caps={"openai/gpt-5.2": "low"})
        )
    )
    store.update_agent(conn, kept, changed)
    new = store.create_agent(conn, store.parse_definition(json.dumps(definition()))).id
    first, second = _versions(conn, kept)
    assert "models" not in json.loads(second)

    conn.executescript(REVERT.read_text())
    want = {**CHAT, "reasoning_effort": "low"}
    assert _versions(conn, kept)[0] == first
    assert [_old_chat(text) for text in _versions(conn, kept)] == [want, want]
    assert [_old_chat(text) for text in _versions(conn, new)] == [
        {"provider": "openai", "model": "gpt-5-mini", "reasoning_effort": None}
    ]
    assert second != _versions(conn, kept)[1]


def test_a_later_upgrade_copies_the_new_choice(conn: sqlite3.Connection) -> None:
    agent_id = _old(conn)
    migrate(conn)
    conn.executescript(REVERT.read_text())
    _pick(conn, agent_id, model="vendor/other")
    assert migrate(conn) == [VERSION]
    (row,) = conn.execute("SELECT * FROM machine_legacy_models").fetchall()
    assert tuple(row) == (agent_id, "openrouter/vendor/other", None)
