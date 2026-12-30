-- Revert migration 20261230182127_provider_call_searches (TASK-293.5).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. components/hagentd/README.md ("How to revert a
-- migration") gives the steps. Run it with sqlite3 -bail, so that an error
-- stops it.
--
-- The older release refuses the definition field machine.provider_tools. One bad
-- definition stops its list of all agents. This file removes the field from each
-- version. It also removes the column and the row in schema_migrations, so a later
-- upgrade adds the column again.
--
-- Limits: the provider tools of each agent and the counts of the web searches are
-- gone. The cost of each call stays.

BEGIN;

UPDATE agent_versions
SET definition = json_remove(definition, '$.machine.provider_tools')
WHERE json_type(definition, '$.machine.provider_tools') IS NOT NULL;

ALTER TABLE provider_calls DROP COLUMN web_searches;

DELETE FROM schema_migrations WHERE version = 20261230182127;

COMMIT;
