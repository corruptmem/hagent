-- TASK-109: each count and time limit is only a runaway detector. The
-- cost budget is the real guardrail. The defaults of these fields are now
-- far above legitimate use:
--
-- - worker.model_calls: 10 to 1000.
-- - worker.tool_calls: 500 to 100000.
-- - budget.max_tool_calls: 20 to 10000.
-- - turns.fix_attempts: 3 to 50.
-- - the installation ceiling sandbox_limits.runs_per_turn: 10 to 1000.
--
-- The stored JSON cannot show if a person set the old default or if the
-- app wrote it, because to_json writes every field (see migration 1350).
-- This migration lifts each stored value that is exactly the old default,
-- in each definition version and in each built-in copy. Another value
-- stays.
--
-- The values of this migration are above the bounds of the release before
-- it, so that release cannot read the changed rows. To go back, the
-- migration first copies each row that it changes, with the old JSON, to
-- the table runaway_limits_backup. After the updates it stores the new
-- JSON too. The file storage/revert/20261202074107_raise_runaway_limits.sql
-- puts the old values back (app/README.md, "How to revert a migration").
--
-- tbl: agent_versions, agents or app_settings. row_key: the JSON array of
-- the primary key ([agent_id, version], [id] or [key]). INSERT OR IGNORE
-- keeps the first copy when the file runs again.

CREATE TABLE IF NOT EXISTS runaway_limits_backup (
    tbl TEXT NOT NULL,
    row_key TEXT NOT NULL,
    old_json TEXT NOT NULL,
    new_json TEXT,
    PRIMARY KEY (tbl, row_key)
) STRICT;

INSERT OR IGNORE INTO runaway_limits_backup (tbl, row_key, old_json)
SELECT 'agent_versions', json_array(agent_id, version), definition
FROM agent_versions
WHERE (json_type(definition, '$.worker.model_calls') = 'integer'
        AND json_extract(definition, '$.worker.model_calls') = 10)
    OR (json_type(definition, '$.worker.tool_calls') = 'integer'
        AND json_extract(definition, '$.worker.tool_calls') = 500)
    OR (json_type(definition, '$.budget.max_tool_calls') = 'integer'
        AND json_extract(definition, '$.budget.max_tool_calls') = 20)
    OR (json_type(definition, '$.turns.fix_attempts') = 'integer'
        AND json_extract(definition, '$.turns.fix_attempts') = 3);

INSERT OR IGNORE INTO runaway_limits_backup (tbl, row_key, old_json)
SELECT 'agents', json_array(id), builtin_definition
FROM agents
WHERE builtin_definition IS NOT NULL
    AND ((json_type(builtin_definition, '$.worker.model_calls') = 'integer'
            AND json_extract(builtin_definition, '$.worker.model_calls') = 10)
        OR (json_type(builtin_definition, '$.worker.tool_calls') = 'integer'
            AND json_extract(builtin_definition, '$.worker.tool_calls') = 500)
        OR (json_type(builtin_definition, '$.budget.max_tool_calls') = 'integer'
            AND json_extract(builtin_definition, '$.budget.max_tool_calls') = 20)
        OR (json_type(builtin_definition, '$.turns.fix_attempts') = 'integer'
            AND json_extract(builtin_definition, '$.turns.fix_attempts') = 3));

INSERT OR IGNORE INTO runaway_limits_backup (tbl, row_key, old_json)
SELECT 'app_settings', json_array(key), value
FROM app_settings
WHERE key = 'sandbox_limits'
    AND json_valid(value)
    AND json_type(value, '$.runs_per_turn') = 'integer'
    AND json_extract(value, '$.runs_per_turn') = 10;

UPDATE agent_versions
SET definition = json_set(definition, '$.worker.model_calls', 1000)
WHERE json_type(definition, '$.worker.model_calls') = 'integer'
    AND json_extract(definition, '$.worker.model_calls') = 10;

UPDATE agents
SET builtin_definition = json_set(builtin_definition, '$.worker.model_calls', 1000)
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.worker.model_calls') = 'integer'
    AND json_extract(builtin_definition, '$.worker.model_calls') = 10;

UPDATE agent_versions
SET definition = json_set(definition, '$.worker.tool_calls', 100000)
WHERE json_type(definition, '$.worker.tool_calls') = 'integer'
    AND json_extract(definition, '$.worker.tool_calls') = 500;

UPDATE agents
SET builtin_definition = json_set(builtin_definition, '$.worker.tool_calls', 100000)
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.worker.tool_calls') = 'integer'
    AND json_extract(builtin_definition, '$.worker.tool_calls') = 500;

UPDATE agent_versions
SET definition = json_set(definition, '$.budget.max_tool_calls', 10000)
WHERE json_type(definition, '$.budget.max_tool_calls') = 'integer'
    AND json_extract(definition, '$.budget.max_tool_calls') = 20;

UPDATE agents
SET builtin_definition = json_set(builtin_definition, '$.budget.max_tool_calls', 10000)
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.budget.max_tool_calls') = 'integer'
    AND json_extract(builtin_definition, '$.budget.max_tool_calls') = 20;

UPDATE app_settings
SET value = json_set(value, '$.runs_per_turn', 1000)
WHERE key = 'sandbox_limits'
    AND json_valid(value)
    AND json_type(value, '$.runs_per_turn') = 'integer'
    AND json_extract(value, '$.runs_per_turn') = 10;

UPDATE agent_versions
SET definition = json_set(definition, '$.turns.fix_attempts', 50)
WHERE json_type(definition, '$.turns.fix_attempts') = 'integer'
    AND json_extract(definition, '$.turns.fix_attempts') = 3;

UPDATE agents
SET builtin_definition = json_set(builtin_definition, '$.turns.fix_attempts', 50)
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.turns.fix_attempts') = 'integer'
    AND json_extract(builtin_definition, '$.turns.fix_attempts') = 3;

UPDATE runaway_limits_backup
SET new_json = (
    SELECT v.definition FROM agent_versions AS v
    WHERE json_array(v.agent_id, v.version) = runaway_limits_backup.row_key
)
WHERE tbl = 'agent_versions' AND new_json IS NULL;

UPDATE runaway_limits_backup
SET new_json = (
    SELECT a.builtin_definition FROM agents AS a
    WHERE json_array(a.id) = runaway_limits_backup.row_key
)
WHERE tbl = 'agents' AND new_json IS NULL;

UPDATE runaway_limits_backup
SET new_json = (
    SELECT s.value FROM app_settings AS s
    WHERE json_array(s.key) = runaway_limits_backup.row_key
)
WHERE tbl = 'app_settings' AND new_json IS NULL;
