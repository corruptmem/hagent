-- TASK-174: the code agent job 'compaction' does nothing since TASK-167.
-- The turn compaction is a reset with no model call, or the provider
-- compaction with the chat model. This migration removes the job from
-- models.jobs of each definition version and each built-in copy, and from
-- the installation setting job_models. The definition model and the
-- settings model also drop the key on load, so an old client, an old
-- agent.toml and an old row still load.
--
-- The release before this migration reads a definition and a job_models
-- setting with no 'compaction' key: the field is optional there. So this
-- migration needs no revert file.

UPDATE agent_versions
SET definition = json_remove(definition, '$.models.jobs.compaction')
WHERE json_valid(definition)
    AND json_type(definition, '$.models.jobs.compaction') IS NOT NULL;

UPDATE agents
SET builtin_definition = json_remove(
    builtin_definition, '$.models.jobs.compaction'
)
WHERE builtin_definition IS NOT NULL
    AND json_valid(builtin_definition)
    AND json_type(builtin_definition, '$.models.jobs.compaction') IS NOT NULL;

UPDATE app_settings
SET value = json_remove(value, '$.compaction')
WHERE key = 'job_models'
    AND json_valid(value)
    AND json_type(value, '$.compaction') IS NOT NULL;
