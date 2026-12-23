-- Revert migration 20261205011930_remove_guardrail_models (TASK-157).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. app/README.md ("How to revert a migration") gives
-- the steps.
--
-- The older release reads a definition with no guardrails.models, but
-- its handlers can then call only the chat, summary and job models. This
-- file puts back each model list that the migration removed (table
-- guardrail_models_backup), where the row still has no list. A definition
-- version that this release wrote has no backup, so it keeps no list. It
-- removes the row of the migration in schema_migrations, so a later
-- upgrade runs the migration again.

UPDATE agent_versions
SET definition = json_set(
    definition,
    '$.guardrails.models',
    json((
        SELECT b.models FROM guardrail_models_backup AS b
        WHERE b.tbl = 'agent_versions'
            AND b.row_key = json_array(agent_versions.agent_id, agent_versions.version)
    ))
)
WHERE json_type(definition, '$.guardrails.models') IS NULL
    AND EXISTS (
        SELECT 1 FROM guardrail_models_backup AS b
        WHERE b.tbl = 'agent_versions'
            AND b.row_key = json_array(agent_versions.agent_id, agent_versions.version)
    );

UPDATE agents
SET builtin_definition = json_set(
    builtin_definition,
    '$.guardrails.models',
    json((
        SELECT b.models FROM guardrail_models_backup AS b
        WHERE b.tbl = 'agents' AND b.row_key = json_array(agents.id)
    ))
)
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.guardrails.models') IS NULL
    AND EXISTS (
        SELECT 1 FROM guardrail_models_backup AS b
        WHERE b.tbl = 'agents' AND b.row_key = json_array(agents.id)
    );

DROP TABLE guardrail_models_backup;

DELETE FROM schema_migrations WHERE version = 20261205011930;
