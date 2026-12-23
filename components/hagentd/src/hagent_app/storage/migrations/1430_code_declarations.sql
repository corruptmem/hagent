-- Task-66.6: the declarations of code agents (design-code-first section 6).
--
-- A code agent declares its subscriptions, schedules and managed outputs
-- in agent.toml. At each reload point the app checks the file and syncs
-- the declarations into the current stores: scheduler_items and
-- managed_outputs.
--
-- declared_id is the ID of a subscription or a schedule in agent.toml,
-- for example "tick". It is NULL for each item that the self tools made.
-- One agent has at most one item for each kind and declared ID.
--
-- code_declarations holds the last valid version of agent.toml of each
-- code agent, in its checked JSON form (data). sha256 is the hash of the
-- file bytes. The app starts the worker with the entry function of this
-- version when a new agent.toml is not valid. data never holds a value
-- that the check refused.

ALTER TABLE scheduler_items ADD COLUMN declared_id TEXT;

CREATE UNIQUE INDEX scheduler_items_declared
    ON scheduler_items (agent_id, kind, declared_id)
    WHERE declared_id IS NOT NULL;

CREATE TABLE code_declarations (
    agent_id TEXT PRIMARY KEY REFERENCES agents (id),
    sha256 TEXT NOT NULL,
    data TEXT NOT NULL,
    applied_at TEXT NOT NULL
) STRICT;
