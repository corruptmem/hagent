-- TASK-271: managed inputs.
--
-- A managed input is an HA entity that a machine agent defines and that a
-- person or an automation changes in HA: a button, a select, a number, a text
-- or a switch. A change becomes an item in an inbox of the agent.
--
-- key names the input inside its agent: the HA unique ID is
-- "<agent_id>_input_<key>". spec is the checked spec as JSON (key, name,
-- platform, device, inbox and the fields of the platform), so that a later
-- optional field needs no migration.
--
-- value is the current value as JSON, or NULL for a button and before the
-- first value. value_at is the time of the last change or of the last press,
-- or NULL before the first one. user_id and user_name name the HA user of the
-- last change. They are NULL when no user is known (an automation) and when
-- the agent set the value. context_id is the HA context ID of the last change.
--
-- Cost: one new table. An older release ignores it, so it needs no revert file.

CREATE TABLE managed_inputs (
    agent_id TEXT NOT NULL REFERENCES agents (id),
    key TEXT NOT NULL,
    spec TEXT NOT NULL,
    value TEXT,
    value_at TEXT,
    user_id TEXT,
    user_name TEXT,
    context_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (agent_id, key)
) STRICT;
