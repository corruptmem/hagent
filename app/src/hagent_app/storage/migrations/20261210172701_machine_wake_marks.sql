-- TASK-210.34: the definition version up to which the app told a machine
-- agent about the changes (design-machine section 11.1).
--
-- machine_wake_marks holds one row for each machine agent.
--   version  the app compared each definition version up to this one. It put
--            a definition_changed wake into the inbox for the changes that
--            need one. An agent with no row has the mark 1, its first
--            version.
--
-- Before this migration the app put a wake for each change at once, so each
-- agent that exists starts at its current version.

CREATE TABLE machine_wake_marks (
    agent_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL
) STRICT;

INSERT INTO machine_wake_marks (agent_id, version)
SELECT a.id, a.current_version
FROM agents AS a
JOIN agent_versions AS v ON v.agent_id = a.id AND v.version = a.current_version
WHERE a.deleted_at IS NULL AND json_extract(v.definition, '$.kind') = 'machine';
