-- TASK-160: one concept of a trigger.
--
-- Before this file, scheduler_items held schedules (kind 'schedule': a
-- timer, a cron schedule or an interval) and subscriptions (kind
-- 'subscription': HA state changes or another HA event type). The core of
-- a pipeline agent could also set a minimum wake-up (wake_up): a turn of
-- the fallback when the agent had no fallback invocation for the interval.
--
-- After this file, each item has the kind 'trigger'. spec.type is 'time'
-- or 'event', and spec.deliver is 'code' (the handlers of a pipeline agent,
-- handle() of a code agent) or 'conversation' (a turn without the code).
--
-- 1. Backup. trigger_items_backup holds each row of scheduler_items as it
--    was (kind and spec). trigger_wake_up_backup holds each removed
--    wake_up value of a definition (tbl agent_versions or agents, row_key
--    the JSON array of the primary key). INSERT OR IGNORE keeps the first
--    copy when the file runs again.
-- 2. Items. SQLite cannot change a CHECK constraint, so the table is built
--    again. A schedule spec loses type (timer, cron, interval): the time
--    field (delay_seconds and at, cron, every_seconds) gives the kind of
--    time trigger. Each schedule gets deliver 'code'. A schedule with
--    review: true keeps review: true (the review mark): its invocations
--    keep the source 'schedule', go through the handlers and carry
--    data.review with the reason 'schedule', as before. A handler that
--    matches data.review therefore still answers them. review: false
--    goes. A subscription spec loses event_type 'state_changed':
--    entity_ids gives a state change trigger. Another event type stays.
--    Each other field stays (note, data, debounce_seconds,
--    include_own_writes, protected). A row that is a trigger already stays
--    as it is, so the file can run again. One exception: an earlier form
--    of this file made a review schedule a conversation trigger. Step 7
--    changes such a row back to code delivery with the review mark.
-- 3. Declared IDs. A code agent had one declared ID space for each kind.
--    Triggers share one space: a subscription whose declared ID is also
--    the declared ID of a schedule of the same agent gets the suffix
--    '_event'. When that ID is taken by another declared ID of the agent
--    (of either kind), the suffix is '_event_2', then '_event_3', up to
--    '_event_9', then '_event_' and the item ID. The alias of the old
--    names in agent.toml and the rewrite of the file
--    (repos/trigger_rewrite.py, event_id) use the same rule up to
--    '_event_9'.
-- 4. Wake-up. Each live agent whose current core sets
--    wake_up.min_interval_seconds gets a time trigger with every_seconds
--    of that interval and deliver 'conversation'. Its instructions are
--    wake_up.note when the core sets one; else the wake-up note of the
--    settings or the default applies, as before. wake_up.note held up to
--    20,000 characters, and trigger instructions hold at most 4,000, so
--    the text is cut to 4,000 characters. The ID is 'wakeup-' and the
--    agent ID, so the file adds it once. A review schedule gets no
--    instructions. Its invocation goes to the handlers. When it reaches
--    the fallback, the router gives the fallback the effective wake-up
--    note, as before. That note now comes from the settings or the
--    default: step 5 removes wake_up.note from the definition. The
--    trigger can pass the maximum count of the agent: the limit applies
--    to the next create.
--    The interval counts from the start of the app, not from the last
--    fallback invocation.
-- 5. Definitions. Each definition version and each built-in copy loses
--    wake_up. The definition model drops the field on load too.
-- 6. manage_changes accepts the target kind 'trigger'. Old rows keep
--    'schedule' and 'subscription'.
-- 7. A row that an earlier form of this file made of a review schedule
--    (backup kind 'schedule' with review: true, now deliver
--    'conversation') gets deliver 'code' and review: true. It loses the
--    instructions that the earlier form copied from wake_up.note when the
--    backup spec had none. Only a run of this file reaches such a row: a
--    database that recorded the earlier form needs the revert file and
--    then a new run.
--
-- scheduler_runs and scheduler_events need no change. A run row of a
-- conversation delivery has the source 'review' (as the old wake-up rows,
-- which have no item), a code delivery the source 'schedule'.
--
-- The file storage/revert/20261205122555_triggers.sql puts the old rows
-- back (app/README.md, "How to revert a migration").

CREATE TABLE IF NOT EXISTS trigger_items_backup (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    spec TEXT NOT NULL,
    declared_id TEXT
) STRICT;

INSERT OR IGNORE INTO trigger_items_backup (id, agent_id, kind, spec, declared_id)
SELECT id, agent_id, kind, spec, declared_id
FROM scheduler_items
WHERE kind IN ('schedule', 'subscription');

CREATE TABLE IF NOT EXISTS trigger_wake_up_backup (
    tbl TEXT NOT NULL,
    row_key TEXT NOT NULL,
    wake_up TEXT NOT NULL,
    PRIMARY KEY (tbl, row_key)
) STRICT;

INSERT OR IGNORE INTO trigger_wake_up_backup (tbl, row_key, wake_up)
SELECT 'agent_versions', json_array(agent_id, version),
    json_extract(definition, '$.wake_up')
FROM agent_versions
WHERE json_type(definition, '$.wake_up') = 'object';

INSERT OR IGNORE INTO trigger_wake_up_backup (tbl, row_key, wake_up)
SELECT 'agents', json_array(id), json_extract(builtin_definition, '$.wake_up')
FROM agents
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.wake_up') = 'object';

-- 2. and 3.: the items.

CREATE TABLE scheduler_items_new (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    kind TEXT NOT NULL CHECK (kind = 'trigger'),
    spec TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    run_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    declared_id TEXT
) STRICT;

INSERT INTO scheduler_items_new (id, agent_id, kind, spec, enabled, run_at,
    created_at, updated_at, declared_id)
SELECT
    s.id,
    s.agent_id,
    'trigger',
    CASE s.kind
        WHEN 'schedule' THEN CASE
            WHEN json_extract(s.spec, '$.review') = 1 THEN json_set(
                json_remove(s.spec, '$.type'),
                '$.type', 'time',
                '$.deliver', 'code',
                '$.review', json('true')
            )
            ELSE json_set(
                json_remove(s.spec, '$.type', '$.review'),
                '$.type', 'time',
                '$.deliver', 'code'
            )
        END
        WHEN 'subscription' THEN json_set(
            CASE WHEN COALESCE(json_extract(s.spec, '$.event_type'), 'state_changed')
                    = 'state_changed'
                THEN json_remove(s.spec, '$.event_type')
                ELSE s.spec END,
            '$.type', 'event',
            '$.deliver', COALESCE(json_extract(s.spec, '$.deliver'), 'code')
        )
        ELSE s.spec
    END,
    s.enabled,
    s.run_at,
    s.created_at,
    s.updated_at,
    CASE
        WHEN s.kind = 'subscription' AND s.declared_id IS NOT NULL
            AND EXISTS (
                SELECT 1 FROM scheduler_items AS o
                WHERE o.agent_id = s.agent_id AND o.kind = 'schedule'
                    AND o.declared_id = s.declared_id
            )
            THEN COALESCE(
                (
                    SELECT s.declared_id || '_event' || c.column2
                    FROM (VALUES (1, ''), (2, '_2'), (3, '_3'), (4, '_4'),
                        (5, '_5'), (6, '_6'), (7, '_7'), (8, '_8'), (9, '_9'))
                        AS c
                    WHERE NOT EXISTS (
                        SELECT 1 FROM scheduler_items AS t
                        WHERE t.agent_id = s.agent_id
                            AND t.declared_id = s.declared_id || '_event' || c.column2
                    )
                    ORDER BY c.column1
                    LIMIT 1
                ),
                s.declared_id || '_event_' || s.id
            )
        ELSE s.declared_id
    END
FROM scheduler_items AS s;

DROP TABLE scheduler_items;

ALTER TABLE scheduler_items_new RENAME TO scheduler_items;

CREATE INDEX scheduler_items_agent ON scheduler_items (agent_id, kind);

CREATE UNIQUE INDEX scheduler_items_declared
    ON scheduler_items (agent_id, kind, declared_id)
    WHERE declared_id IS NOT NULL;

-- 4.: the wake-up of each live agent becomes a conversation trigger.

INSERT OR IGNORE INTO scheduler_items (id, agent_id, kind, spec, enabled,
    run_at, created_at, updated_at, declared_id)
SELECT
    'wakeup-' || a.id,
    a.id,
    'trigger',
    json_object(
        'type', 'time',
        'every_seconds',
        CAST(json_extract(v.definition, '$.wake_up.min_interval_seconds') AS INTEGER),
        'deliver', 'conversation',
        'note', 'The minimum wake-up of the core (TASK-160).'
    ),
    1,
    NULL,
    strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'),
    strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'),
    NULL
FROM agents AS a
JOIN agent_versions AS v ON v.agent_id = a.id AND v.version = a.current_version
WHERE a.deleted_at IS NULL
    AND COALESCE(json_extract(v.definition, '$.kind'), 'pipeline') != 'code'
    AND json_type(v.definition, '$.wake_up.min_interval_seconds') = 'integer';

UPDATE scheduler_items
SET spec = json_set(
    spec,
    '$.instructions',
    (
        SELECT substr(json_extract(v.definition, '$.wake_up.note'), 1, 4000)
        FROM agents AS a
        JOIN agent_versions AS v
            ON v.agent_id = a.id AND v.version = a.current_version
        WHERE a.id = scheduler_items.agent_id
    )
)
WHERE id = 'wakeup-' || agent_id
    AND json_extract(spec, '$.deliver') = 'conversation'
    AND json_type(spec, '$.instructions') IS NULL
    AND (
        SELECT json_type(v.definition, '$.wake_up.note')
        FROM agents AS a
        JOIN agent_versions AS v
            ON v.agent_id = a.id AND v.version = a.current_version
        WHERE a.id = scheduler_items.agent_id
    ) = 'text';

-- 5.: the definitions.

UPDATE agent_versions
SET definition = json_remove(definition, '$.wake_up')
WHERE json_type(definition, '$.wake_up') IS NOT NULL;

UPDATE agents
SET builtin_definition = json_remove(builtin_definition, '$.wake_up')
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.wake_up') IS NOT NULL;

-- 6.: manage_changes.

CREATE TABLE manage_changes_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    changed_at TEXT NOT NULL,
    actor_agent_id TEXT NOT NULL,
    invocation_id TEXT,
    tool TEXT NOT NULL,
    action TEXT NOT NULL,
    target_kind TEXT NOT NULL CHECK (
        target_kind IN (
            'agent', 'rule', 'trigger', 'schedule', 'subscription', 'store',
            'file', 'settings'
        )
    ),
    target_id TEXT,
    target_path TEXT,
    target_version INTEGER,
    settings_entry_id INTEGER,
    approval_request_id TEXT,
    approved_by TEXT
) STRICT;

INSERT INTO manage_changes_new (id, changed_at, actor_agent_id, invocation_id,
    tool, action, target_kind, target_id, target_path, target_version,
    settings_entry_id, approval_request_id, approved_by)
SELECT id, changed_at, actor_agent_id, invocation_id, tool, action,
    target_kind, target_id, target_path, target_version, settings_entry_id,
    approval_request_id, approved_by
FROM manage_changes;

DROP TABLE manage_changes;

ALTER TABLE manage_changes_new RENAME TO manage_changes;

CREATE INDEX manage_changes_target ON manage_changes (target_kind, target_id);
CREATE INDEX manage_changes_actor ON manage_changes (actor_agent_id, changed_at);

-- 7.: a review schedule of an earlier form of this file.

UPDATE scheduler_items
SET spec = json_set(
    CASE
        WHEN (
            SELECT json_type(b.spec, '$.instructions')
            FROM trigger_items_backup AS b WHERE b.id = scheduler_items.id
        ) IS NULL THEN json_remove(spec, '$.instructions')
        ELSE spec
    END,
    '$.deliver', 'code',
    '$.review', json('true')
)
WHERE json_extract(spec, '$.type') = 'time'
    AND json_extract(spec, '$.deliver') = 'conversation'
    AND id IN (
        SELECT b.id FROM trigger_items_backup AS b
        WHERE b.kind = 'schedule' AND json_extract(b.spec, '$.review') = 1
    );
