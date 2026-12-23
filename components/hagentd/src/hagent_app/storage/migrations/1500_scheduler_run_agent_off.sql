-- TASK-78: a schedule run or a minimum wake-up of a turned-off agent no
-- longer goes to the router. scheduler_runs records it as
-- 'skipped_agent_off'. SQLite cannot change a CHECK constraint, so the
-- table is built again with the same rows.

CREATE TABLE scheduler_runs_new (
    id INTEGER PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    item_id TEXT,
    source TEXT NOT NULL CHECK (source IN ('schedule', 'review')),
    due_at TEXT NOT NULL,
    at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN (
            'submitted',
            'refused',
            'skipped_missed',
            'skipped_min_interval',
            'skipped_unavailable',
            'deferred',
            'skipped_agent_off'
        )
    ),
    missed_count INTEGER NOT NULL DEFAULT 1,
    invocation_id TEXT,
    result_status TEXT,
    result_code TEXT
) STRICT;

INSERT INTO scheduler_runs_new (id, agent_id, item_id, source, due_at, at,
    status, missed_count, invocation_id, result_status, result_code)
SELECT id, agent_id, item_id, source, due_at, at, status, missed_count,
    invocation_id, result_status, result_code
FROM scheduler_runs;

DROP TABLE scheduler_runs;

ALTER TABLE scheduler_runs_new RENAME TO scheduler_runs;

CREATE INDEX scheduler_runs_agent ON scheduler_runs (agent_id, at);
