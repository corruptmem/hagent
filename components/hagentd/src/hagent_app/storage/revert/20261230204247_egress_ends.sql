-- Revert migration 20261230204247_egress_ends (TASK-293.16).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. components/hagentd/README.md ("How to revert a
-- migration") gives the steps. Run it with sqlite3 -bail, so that an error
-- stops it.
--
-- The older release refuses the definition field machine.egress_ends. It has no hosts
-- that end by themselves: each host on the list stays open. So this file removes each
-- host with an end from the list, and then the field, in each version.
--
-- Limits: each host with an end is gone, also one that was still open.

BEGIN;

UPDATE agent_versions
SET definition = json_remove(
    json_set(
        definition,
        '$.machine.egress',
        (
            SELECT json_group_array(e.value)
            FROM json_each(definition, '$.machine.egress') AS e
            WHERE e.value NOT IN (
                SELECT k.key FROM json_each(definition, '$.machine.egress_ends') AS k
            )
        )
    ),
    '$.machine.egress_ends'
)
WHERE json_type(definition, '$.machine.egress_ends') IS NOT NULL;

DELETE FROM schema_migrations WHERE version = 20261230204247;

COMMIT;
