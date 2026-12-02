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
