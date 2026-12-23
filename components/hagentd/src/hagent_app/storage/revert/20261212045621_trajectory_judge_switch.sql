-- Revert migration 20261212045621_trajectory_judge_switch (TASK-242).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. app/README.md ("How to revert a migration") gives
-- the steps.
--
-- The older release cannot parse the definition field trajectory_judge.
-- This file removes it from each definition. Where the switch is off, it
-- first sets the old flag capabilities.trajectory_judge to false. Release
-- 0.6.0 reads that flag, so the judge stays off there. A release between
-- TASK-82.1 and this migration has no switch: the judge is on there.
--
-- The file removes the row of the migration in schema_migrations, so a
-- later upgrade runs the migration again.

UPDATE agent_versions
SET definition = json_set(definition, '$.capabilities', json('{}'))
WHERE json_type(definition, '$.trajectory_judge.enabled') = 'false'
    AND json_type(definition, '$.capabilities') IS NOT 'object';

UPDATE agent_versions
SET definition = json_set(definition, '$.capabilities.trajectory_judge', json('false'))
WHERE json_type(definition, '$.trajectory_judge.enabled') = 'false';

UPDATE agent_versions
SET definition = json_remove(definition, '$.trajectory_judge')
WHERE json_type(definition, '$.trajectory_judge') IS NOT NULL;

UPDATE agents
SET builtin_definition = json_remove(builtin_definition, '$.trajectory_judge')
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.trajectory_judge') IS NOT NULL;

DELETE FROM schema_migrations WHERE version = 20261212045621;
