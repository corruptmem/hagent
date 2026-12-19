"""The removed code agent settings (TASK-82.1).

A code agent definition no longer holds ``capabilities``, ``worker``,
``budget.max_tool_calls`` or ``budget.max_tokens``. An old definition that
holds them still loads, and the next save leaves them out. A pipeline agent
keeps its turn limits.
"""

from __future__ import annotations

import json
from pathlib import Path

from hagent_app.agents import store
from hagent_app.agents.definition import AgentDefinition
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import definition

OLD_FIELDS = {
    "capabilities": {"refine_output": True, "goal": False},
    "worker": {"tool_calls": 5, "processes": 8},
    "budget": {"daily_usd": 2.0, "max_tool_calls": 50, "max_tokens": 5000},
}


def _old(kind: str) -> dict[str, object]:
    return definition(kind=kind, **OLD_FIELDS)


def test_an_old_code_definition_loads_without_the_removed_fields() -> None:
    loaded = AgentDefinition.model_validate(_old("code"))
    data = loaded.to_data()
    assert "capabilities" not in data
    assert "worker" not in data
    assert data["budget"] == {"daily_usd": 2.0}
    assert loaded.budget.max_tool_calls is None
    # The pipeline turn limits are not for code agents: the defaults stand
    # in for a reader that asks.
    assert loaded.budget.tool_calls_limit == 10_000


def test_a_new_code_definition_has_no_removed_field() -> None:
    data = AgentDefinition.model_validate(definition(kind="code")).to_data()
    assert not {"capabilities", "worker"} & data.keys()
    assert not {"max_tool_calls", "max_tokens"} & data["budget"].keys()
    # The dump loads again.
    assert AgentDefinition.from_json(json.dumps(data)).to_data() == data


def test_the_next_save_drops_the_removed_fields(tmp_path: Path) -> None:
    """AC1: the stored row of an old definition keeps the fields until the
    next save; the next save leaves them out."""
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, default_source())
    agent = store.create_agent(
        conn, store.parse_definition(json.dumps(definition(kind="code")))
    )
    # An old row: written before TASK-82.1.
    conn.execute(
        "UPDATE agent_versions SET definition = json_set(definition, "
        "'$.capabilities', json(?), '$.worker', json(?), "
        "'$.budget.max_tool_calls', 50) WHERE agent_id = ?",
        (
            json.dumps(OLD_FIELDS["capabilities"]),
            json.dumps(OLD_FIELDS["worker"]),
            agent.id,
        ),
    )
    found = store.get_agent(conn, agent.id)
    assert found is not None
    changed = found.definition.model_copy(update={"name": "Renamed"})
    store.update_agent(conn, agent.id, changed, base_version=found.version)
    row = json.loads(
        conn.execute(
            "SELECT definition FROM agent_versions WHERE agent_id = ? "
            "ORDER BY version DESC LIMIT 1",
            (agent.id,),
        ).fetchone()[0]
    )
    assert row["name"] == "Renamed"
    assert not {"capabilities", "worker"} & row.keys()
    assert "max_tool_calls" not in row["budget"]
