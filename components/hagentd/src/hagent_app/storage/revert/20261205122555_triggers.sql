-- Revert migration 20261205122555_triggers (TASK-160).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. app/README.md ("How to revert a migration") gives
-- the steps.
--
-- The older release reads only the kinds 'schedule' and 'subscription' in
-- scheduler_items, and it reads wake_up in each definition. This file:
--
-- 1. builds scheduler_items again with the old kinds. A row with a backup
--    (trigger_items_backup) gets its old kind, spec and declared ID back,
--    and keeps its current state (on or off, due time). A trigger that
--    this release made gets the old form: a time trigger becomes a
--    schedule (type timer, cron or interval; deliver 'conversation' or
--    the review mark becomes review: true), an event trigger a
--    subscription. The
--    instructions go. The wake-up triggers of the migration ('wakeup-'
--    and the agent ID) go: step 2 puts the wake-up back.
-- 2. puts back each wake_up value that the migration removed, where the
--    row has no wake_up now.
-- 3. removes the row of the migration in schema_migrations, so a later
--    upgrade runs the migration again.
--
-- manage_changes keeps its wider CHECK: the older release only writes the
-- old kinds.

CREATE TABLE scheduler_items_old (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    kind TEXT NOT NULL CHECK (kind IN ('schedule', 'subscription')),
    spec TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    run_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    declared_id TEXT
) STRICT;

INSERT INTO scheduler_items_old (id, agent_id, kind, spec, enabled, run_at,
    created_at, updated_at, declared_id)
SELECT
    s.id,
    s.agent_id,
    COALESCE(
        b.kind,
        CASE json_extract(s.spec, '$.type')
            WHEN 'event' THEN 'subscription' ELSE 'schedule' END
    ),
    COALESCE(
        b.spec,
        CASE json_extract(s.spec, '$.type')
            WHEN 'event' THEN json_set(
                json_remove(s.spec, '$.type', '$.deliver', '$.instructions'),
                '$.event_type',
                COALESCE(json_extract(s.spec, '$.event_type'), 'state_changed')
            )
            ELSE json_set(
                json_remove(s.spec, '$.type', '$.deliver', '$.instructions'),
                '$.type',
                CASE
                    WHEN json_type(s.spec, '$.cron') IS NOT NULL THEN 'cron'
                    WHEN json_type(s.spec, '$.every_seconds') IS NOT NULL
                        THEN 'interval'
                    ELSE 'timer'
                END,
                '$.review',
                json(CASE WHEN json_extract(s.spec, '$.deliver') = 'conversation'
                        OR json_extract(s.spec, '$.review') = 1
                    THEN 'true' ELSE 'false' END)
            )
        END
    ),
    s.enabled,
    s.run_at,
    s.created_at,
    s.updated_at,
    CASE WHEN b.id IS NOT NULL THEN b.declared_id ELSE s.declared_id END
FROM scheduler_items AS s
LEFT JOIN trigger_items_backup AS b ON b.id = s.id
WHERE s.id != 'wakeup-' || s.agent_id;

DROP TABLE scheduler_items;

ALTER TABLE scheduler_items_old RENAME TO scheduler_items;

CREATE INDEX scheduler_items_agent ON scheduler_items (agent_id, kind);

CREATE UNIQUE INDEX scheduler_items_declared
    ON scheduler_items (agent_id, kind, declared_id)
    WHERE declared_id IS NOT NULL;

UPDATE agent_versions
SET definition = json_set(
    definition,
    '$.wake_up',
    json((
        SELECT b.wake_up FROM trigger_wake_up_backup AS b
        WHERE b.tbl = 'agent_versions'
            AND b.row_key = json_array(agent_versions.agent_id, agent_versions.version)
    ))
)
WHERE json_type(definition, '$.wake_up') IS NULL
    AND EXISTS (
        SELECT 1 FROM trigger_wake_up_backup AS b
        WHERE b.tbl = 'agent_versions'
            AND b.row_key = json_array(agent_versions.agent_id, agent_versions.version)
    );

UPDATE agents
SET builtin_definition = json_set(
    builtin_definition,
    '$.wake_up',
    json((
        SELECT b.wake_up FROM trigger_wake_up_backup AS b
        WHERE b.tbl = 'agents' AND b.row_key = json_array(agents.id)
    ))
)
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.wake_up') IS NULL
    AND EXISTS (
        SELECT 1 FROM trigger_wake_up_backup AS b
        WHERE b.tbl = 'agents' AND b.row_key = json_array(agents.id)
    );

DELETE FROM schema_migrations WHERE version = 20261205122555;

DROP TABLE trigger_items_backup;

DROP TABLE trigger_wake_up_backup;
