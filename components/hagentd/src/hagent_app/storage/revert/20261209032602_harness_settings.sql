-- Revert migration 20261209032602_harness_settings (TASK-208.4).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. app/README.md ("How to revert a migration") gives
-- the steps.
--
-- The older release reads the settings with their old names. This file
-- puts back each old row from harness_settings_backup, and deletes the
-- scoped rows of the harnesses pipeline and code and the general row
-- no_agent_daily_budget_usd: the older release ignores them. The API keys
-- (api_key.<provider>) stay. A change of a harness setting after the
-- migration is lost. A settings history entry written after the migration
-- holds scoped names: a restore of it on the older release sets each
-- setting of the entry to its default.
--
-- The file drops harness_settings_backup, so that a later upgrade backs up
-- the rows of that time. It drops the column agents.kind, its index and its
-- trigger, and it removes the row of the migration in schema_migrations,
-- so a later upgrade runs the migration again and reads the kind of each
-- agent again.

INSERT OR REPLACE INTO app_settings (key, value, updated_at)
SELECT key, value, updated_at FROM harness_settings_backup;

DELETE FROM app_settings
WHERE key LIKE 'pipeline.%'
    OR key LIKE 'code.%'
    OR key = 'no_agent_daily_budget_usd';

DROP TABLE IF EXISTS harness_settings_backup;

DROP TRIGGER IF EXISTS agents_kind_on_create;

DROP INDEX IF EXISTS agents_kind;

ALTER TABLE agents DROP COLUMN kind;

DELETE FROM schema_migrations WHERE version = 20261209032602;
