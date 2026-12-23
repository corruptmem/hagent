-- TASK-83: the values of the declared inputs of code agents.
--
-- A code agent declares its inputs in [inputs] of agent.toml. The last
-- valid version (code_declarations) holds the specs. This table holds the
-- value that a person or an automation set in HA, one row for each agent
-- and input key. A button has no value: its row holds the time of the last
-- press only. value is JSON text, or NULL. user_id is the HA user who set
-- the value, or NULL for a change without a user (an automation).
-- context_id is the HA context ID of the change.
--
-- A sync of agent.toml deletes the row of each input that the new version
-- does not declare, and resets a value that the new spec refuses.

CREATE TABLE code_input_values (
    agent_id TEXT NOT NULL REFERENCES agents (id),
    key TEXT NOT NULL,
    value TEXT,
    value_at TEXT NOT NULL,
    user_id TEXT,
    context_id TEXT,
    PRIMARY KEY (agent_id, key)
) STRICT;
