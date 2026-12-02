-- Revert migration 20261202074107_raise_runaway_limits (TASK-109).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. app/README.md ("How to revert a migration") gives
-- the steps.
--
-- 1. A row that did not change after the migration (its JSON is new_json)
--    gets its old JSON back, byte for byte.
-- 2. A row that changed after the migration keeps the change. Only a field
--    that still holds the new value of the migration gets its old value.
-- 3. The row of the migration in schema_migrations goes away, so a later
--    upgrade runs the migration again. The backup table stays.

UPDATE agent_versions
SET definition = b.old_json
FROM runaway_limits_backup AS b
WHERE b.tbl = 'agent_versions'
    AND b.row_key = json_array(agent_versions.agent_id, agent_versions.version)
    AND agent_versions.definition = b.new_json;

UPDATE agents
SET builtin_definition = b.old_json
FROM runaway_limits_backup AS b
WHERE b.tbl = 'agents'
    AND b.row_key = json_array(agents.id)
    AND agents.builtin_definition = b.new_json;

UPDATE app_settings
SET value = b.old_json
FROM runaway_limits_backup AS b
WHERE b.tbl = 'app_settings'
    AND b.row_key = json_array(app_settings.key)
    AND app_settings.value = b.new_json;

-- Step 2: the rows that changed after the migration, field by field.

UPDATE agent_versions
SET definition = json_set(definition, '$.worker.model_calls', 10)
FROM runaway_limits_backup AS b
WHERE b.tbl = 'agent_versions'
    AND b.row_key = json_array(agent_versions.agent_id, agent_versions.version)
    AND json_extract(definition, '$.worker.model_calls') = 1000
    AND json_extract(b.old_json, '$.worker.model_calls') = 10;

UPDATE agent_versions
SET definition = json_set(definition, '$.worker.tool_calls', 500)
FROM runaway_limits_backup AS b
WHERE b.tbl = 'agent_versions'
    AND b.row_key = json_array(agent_versions.agent_id, agent_versions.version)
    AND json_extract(definition, '$.worker.tool_calls') = 100000
    AND json_extract(b.old_json, '$.worker.tool_calls') = 500;

UPDATE agent_versions
SET definition = json_set(definition, '$.budget.max_tool_calls', 20)
FROM runaway_limits_backup AS b
WHERE b.tbl = 'agent_versions'
    AND b.row_key = json_array(agent_versions.agent_id, agent_versions.version)
    AND json_extract(definition, '$.budget.max_tool_calls') = 10000
    AND json_extract(b.old_json, '$.budget.max_tool_calls') = 20;

UPDATE agent_versions
SET definition = json_set(definition, '$.turns.fix_attempts', 3)
FROM runaway_limits_backup AS b
WHERE b.tbl = 'agent_versions'
    AND b.row_key = json_array(agent_versions.agent_id, agent_versions.version)
    AND json_extract(definition, '$.turns.fix_attempts') = 50
    AND json_extract(b.old_json, '$.turns.fix_attempts') = 3;

UPDATE agents
SET builtin_definition = json_set(builtin_definition, '$.worker.model_calls', 10)
FROM runaway_limits_backup AS b
WHERE b.tbl = 'agents'
    AND b.row_key = json_array(agents.id)
    AND json_extract(builtin_definition, '$.worker.model_calls') = 1000
    AND json_extract(b.old_json, '$.worker.model_calls') = 10;

UPDATE agents
SET builtin_definition = json_set(builtin_definition, '$.worker.tool_calls', 500)
FROM runaway_limits_backup AS b
WHERE b.tbl = 'agents'
    AND b.row_key = json_array(agents.id)
    AND json_extract(builtin_definition, '$.worker.tool_calls') = 100000
    AND json_extract(b.old_json, '$.worker.tool_calls') = 500;

UPDATE agents
SET builtin_definition = json_set(builtin_definition, '$.budget.max_tool_calls', 20)
FROM runaway_limits_backup AS b
WHERE b.tbl = 'agents'
    AND b.row_key = json_array(agents.id)
    AND json_extract(builtin_definition, '$.budget.max_tool_calls') = 10000
    AND json_extract(b.old_json, '$.budget.max_tool_calls') = 20;

UPDATE agents
SET builtin_definition = json_set(builtin_definition, '$.turns.fix_attempts', 3)
FROM runaway_limits_backup AS b
WHERE b.tbl = 'agents'
    AND b.row_key = json_array(agents.id)
    AND json_extract(builtin_definition, '$.turns.fix_attempts') = 50
    AND json_extract(b.old_json, '$.turns.fix_attempts') = 3;

UPDATE app_settings
SET value = json_set(value, '$.runs_per_turn', 10)
FROM runaway_limits_backup AS b
WHERE b.tbl = 'app_settings'
    AND b.row_key = json_array(app_settings.key)
    AND json_valid(value)
    AND json_extract(value, '$.runs_per_turn') = 1000
    AND json_extract(b.old_json, '$.runs_per_turn') = 10;

DELETE FROM schema_migrations WHERE version = 20261202074107;
