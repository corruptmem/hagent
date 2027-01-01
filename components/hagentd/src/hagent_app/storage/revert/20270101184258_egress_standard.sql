-- Revert migration 20270101184258_egress_standard (TASK-321).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. components/hagentd/README.md ("How to revert a
-- migration") gives the steps. Run it with sqlite3 -bail, so that an error
-- stops it.
--
-- The older release refuses the definition field machine.egress_standard. This file
-- removes it from each version. A version that is no JSON stays as it is.
--
-- Limits: an agent then reaches only the hosts of its own list. The older release
-- ignores the setting machine.egress_standard_hosts, so the row of it stays.

BEGIN;

UPDATE agent_versions
SET definition = json_remove(definition, '$.machine.egress_standard')
WHERE CASE WHEN json_valid(definition)
    THEN json_type(definition, '$.machine.egress_standard') END IS NOT NULL;

DELETE FROM schema_migrations WHERE version = 20270101184258;

COMMIT;
