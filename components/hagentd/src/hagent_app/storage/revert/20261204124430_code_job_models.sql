-- Revert migration 20261204124430_code_job_models (TASK-143).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. app/README.md ("How to revert a migration") gives
-- the steps.
--
-- The older release has no field models.jobs and refuses a definition
-- with it. Each definition of this release has the field, also a
-- pipeline agent (an empty table). So the file removes the field from
-- each definition version and each built-in copy. The job models of each
-- agent are lost. Then it puts back each summary model that the migration
-- removed (table code_summary_backup), where the row still has no summary
-- model. It removes the row of the migration in schema_migrations, so a
-- later upgrade runs the migration again.

UPDATE agent_versions
SET definition = json_remove(definition, '$.models.jobs')
WHERE json_type(definition, '$.models.jobs') IS NOT NULL;

UPDATE agents
SET builtin_definition = json_remove(builtin_definition, '$.models.jobs')
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.models.jobs') IS NOT NULL;

UPDATE agent_versions
SET definition = json_set(
    definition,
    '$.models.summary',
    json((
        SELECT b.summary FROM code_summary_backup AS b
        WHERE b.tbl = 'agent_versions'
            AND b.row_key = json_array(agent_versions.agent_id, agent_versions.version)
    ))
)
WHERE json_type(definition, '$.models.summary') IS NOT 'object'
    AND EXISTS (
        SELECT 1 FROM code_summary_backup AS b
        WHERE b.tbl = 'agent_versions'
            AND b.row_key = json_array(agent_versions.agent_id, agent_versions.version)
    );

UPDATE agents
SET builtin_definition = json_set(
    builtin_definition,
    '$.models.summary',
    json((
        SELECT b.summary FROM code_summary_backup AS b
        WHERE b.tbl = 'agents' AND b.row_key = json_array(agents.id)
    ))
)
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.models.summary') IS NOT 'object'
    AND EXISTS (
        SELECT 1 FROM code_summary_backup AS b
        WHERE b.tbl = 'agents' AND b.row_key = json_array(agents.id)
    );

DROP TABLE code_summary_backup;

DELETE FROM schema_migrations WHERE version = 20261204124430;
