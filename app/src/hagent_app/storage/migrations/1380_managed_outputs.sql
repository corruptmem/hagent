-- Task-64: managed outputs (ADR 2026-11-26).
--
-- A managed output is an HA entity that an agent defines with the self
-- tools. The hagent integration creates it under the device of the agent.
-- Only the owning agent writes its value, with output.set or a rule write.
--
-- id is the item ID of the self tools. key names the output inside its
-- agent: the HA unique ID is "<agent_id>_output_<key>". spec is the checked
-- spec as JSON (key, name, platform and the optional fields), so that a
-- later optional field needs no migration.
--
-- value is the current value as JSON, or NULL before the first write.
-- value_at is the time of the last change of the value. last_confirmed is
-- the time of the last write, also of a write with an unchanged value.
-- context_id is the HA context ID that the integration uses for the state
-- write of the last change, so that the own-write tracker knows it.

CREATE TABLE managed_outputs (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    key TEXT NOT NULL,
    spec TEXT NOT NULL,
    value TEXT,
    value_at TEXT,
    last_confirmed TEXT,
    context_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (agent_id, key)
) STRICT;
