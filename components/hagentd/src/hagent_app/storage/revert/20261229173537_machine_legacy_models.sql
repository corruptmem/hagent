-- Revert migration 20261229173537_machine_legacy_models (TASK-247).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. components/hagentd/README.md ("How to revert a
-- migration") gives the steps. Run it with sqlite3 -bail, so that an error
-- stops it.
--
-- The older release needs models.chat in each definition, and refuses the
-- field machine.effort_caps. One bad definition stops its list of all agents.
-- This file writes the saved model and effort into each version with no chat
-- model. An agent that the new release made has no saved choice. It gets the
-- default of the older release: openai/gpt-5-mini with no effort.
--
-- Run the file also when nothing changed after the upgrade. It removes the
-- table and the row in schema_migrations, so a later upgrade copies the
-- choices again. Else a model that the operator picks in the older release
-- is lost at that upgrade.
--
-- Limits: the effort caps are gone. A model that a program in a machine
-- chose for itself stays in the machine, and no definition shows it.

BEGIN;

WITH choice AS (
    SELECT v.agent_id, v.version, coalesce(m.model_key, 'openai/gpt-5-mini') AS key,
           m.effort
    FROM agent_versions AS v
    LEFT JOIN machine_legacy_models AS m ON m.agent_id = v.agent_id
    WHERE json_type(v.definition, '$.models.chat') IS NULL
)
UPDATE agent_versions
SET definition = json_set(definition, '$.models', json_object('chat', json_object(
    'provider', substr(c.key, 1, instr(c.key, '/') - 1),
    'model', substr(c.key, instr(c.key, '/') + 1),
    'reasoning_effort', c.effort)))
FROM choice AS c
WHERE c.agent_id = agent_versions.agent_id AND c.version = agent_versions.version;

UPDATE agent_versions
SET definition = json_remove(definition, '$.machine.effort_caps')
WHERE json_type(definition, '$.machine.effort_caps') IS NOT NULL;

DROP TABLE machine_legacy_models;

DELETE FROM schema_migrations WHERE version = 20261229173537;

COMMIT;
