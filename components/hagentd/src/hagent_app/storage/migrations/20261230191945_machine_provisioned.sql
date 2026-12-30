-- The agents that have or had a machine (TASK-293.20). The app writes the row
-- before the first start of the machine. When Incus then has no machine for the
-- agent, its files are lost or are somewhere else: an export says so, and does not
-- call the agent new.
CREATE TABLE machine_provisioned (
    agent_id TEXT PRIMARY KEY REFERENCES agents (id),
    created_at TEXT NOT NULL
);

-- Each of these rows came from a machine.
INSERT INTO machine_provisioned (agent_id, created_at)
SELECT agent_id, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
FROM (
    SELECT agent_id FROM machine_versions
    UNION SELECT agent_id FROM machine_reverts
    UNION SELECT agent_id FROM machine_state_marks
    UNION SELECT agent_id FROM machine_states
)
WHERE agent_id IN (SELECT id FROM agents WHERE deleted_at IS NULL);
