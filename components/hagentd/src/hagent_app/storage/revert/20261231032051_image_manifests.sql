-- Revert migration 20261231032051_image_manifests (TASK-297.1).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. components/hagentd/README.md ("How to revert a
-- migration") gives the steps. Run it with sqlite3 -bail, so that an error
-- stops it.
--
-- The older release refuses the definition field machine.template. One bad
-- definition stops its list of all agents. This file removes the field from each
-- version. A version that is no JSON stays as it is. The file also removes the two columns and the row in schema_migrations, so a
-- later upgrade adds the columns again.
--
-- Limits: the chosen skills and settings of each template are gone. The agent then
-- uses the defaults of its image. After a later upgrade, the page of an agent from
-- before it shows no skills and no settings of the template.

BEGIN;

UPDATE agent_versions
SET definition = json_remove(definition, '$.machine.template')
WHERE CASE WHEN json_valid(definition)
    THEN json_type(definition, '$.machine.template') END IS NOT NULL;

ALTER TABLE machine_images DROP COLUMN manifest;
ALTER TABLE machine_agent_images DROP COLUMN manifest;

DELETE FROM schema_migrations WHERE version = 20261231032051;

COMMIT;
