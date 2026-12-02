-- Revert migration 20261202120832_library_skills (TASK-115).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. app/README.md ("How to revert a migration") gives
-- the steps.
--
-- The older release has no field library_skills and refuses a definition
-- with it. Each definition of this release has the field, also a
-- pipeline agent saved after the upgrade (the value is null). So the file
-- removes the field from each definition version and each built-in copy.
-- It removes the setting library_skills_default, and the row of the
-- migration in schema_migrations, so a later upgrade runs the migration
-- again. The selection of each agent is lost.

UPDATE agent_versions
SET definition = json_remove(definition, '$.library_skills')
WHERE json_type(definition, '$.library_skills') IS NOT NULL;

UPDATE agents
SET builtin_definition = json_remove(builtin_definition, '$.library_skills')
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.library_skills') IS NOT NULL;

DELETE FROM app_settings WHERE key = 'library_skills_default';

DELETE FROM schema_migrations WHERE version = 20261202120832;
