-- TASK-126: the stale-outputs warning of each code agent.
--
-- The wake service adds one error reason for each new set of stale
-- required outputs of a code agent. This table holds the set that it
-- reported last: fingerprint is 'stale_outputs:<keys>' (the keys, sorted).
-- The same set adds no second reason, also after an app restart. The row
-- goes when no required output of the agent is stale.

CREATE TABLE code_stale_outputs (
    agent_id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    reported_at TEXT NOT NULL
) STRICT;
