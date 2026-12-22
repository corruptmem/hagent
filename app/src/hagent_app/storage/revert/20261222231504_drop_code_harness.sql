-- Revert migration 20261222231504_drop_code_harness (TASK-255.4).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. app/README.md ("How to revert a migration") gives
-- the steps. Run it with sqlite3 -bail, so that an error stops it.
--
-- The older release needs the tables of the code harness: it does not
-- start without them. This file builds them again, empty, with the
-- constraints and indexes of the older release. It puts back the settings
-- of the code harness from code_settings_backup (where the setting has no
-- row), removes machine.record_retention (the older release does not know
-- it), drops the backup table and removes the row of the migration in
-- schema_migrations.
--
-- Limit: the rows of the dropped tables are gone. A code agent of the older
-- release starts with no turns, no invocation records and no environment
-- approval. The flag code_read of the old permitted reads stays set.

BEGIN;

CREATE TABLE sandbox_uids (
    agent_id TEXT PRIMARY KEY,
    uid INTEGER NOT NULL UNIQUE,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE code_retention_legacy (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    through INTEGER NOT NULL,
    next_id INTEGER NOT NULL
) STRICT;

CREATE TABLE code_retention (
    agent_id TEXT PRIMARY KEY,
    turns_through INTEGER NOT NULL DEFAULT 0,
    calls_through INTEGER NOT NULL DEFAULT 0
) STRICT;

CREATE TABLE code_repo_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    kind TEXT NOT NULL,
    path TEXT,
    detail TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX code_repo_events_agent ON code_repo_events (agent_id, id);

CREATE TABLE code_guarded_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    path TEXT NOT NULL,
    source TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('accepted', 'rejected')),
    flags TEXT NOT NULL DEFAULT '[]',
    reason TEXT NOT NULL DEFAULT '',
    answers TEXT NOT NULL DEFAULT '[]',
    diff TEXT NOT NULL DEFAULT '',
    applied TEXT NOT NULL DEFAULT '',
    turn_id INTEGER,
    created_at TEXT NOT NULL
, operator_sha TEXT) STRICT;

CREATE INDEX code_guarded_changes_agent ON code_guarded_changes (agent_id, id);

CREATE TABLE code_envs (
    agent_id TEXT PRIMARY KEY REFERENCES agents (id),
    pyproject BLOB NOT NULL,
    lock BLOB NOT NULL,
    digest TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    built_digest TEXT,
    build TEXT,
    built_at TEXT,
    failed_digest TEXT,
    failed_at TEXT,
    error TEXT
) STRICT;

CREATE TABLE code_declarations (
    agent_id TEXT PRIMARY KEY REFERENCES agents (id),
    sha256 TEXT NOT NULL,
    data TEXT NOT NULL,
    applied_at TEXT NOT NULL
) STRICT;

CREATE TABLE code_input_values (
    agent_id TEXT NOT NULL REFERENCES agents (id),
    key TEXT NOT NULL,
    value TEXT,
    value_at TEXT NOT NULL,
    user_id TEXT,
    context_id TEXT,
    PRIMARY KEY (agent_id, key)
) STRICT;

CREATE TABLE code_shadow_writes (
    id INTEGER PRIMARY KEY,
    agent_id TEXT NOT NULL,
    invocation_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL
        CHECK (kind IN ('ha_write', 'output', 'peer_message', 'write')),
    tool TEXT NOT NULL,
    target TEXT,
    entities TEXT NOT NULL DEFAULT '[]',
    arguments TEXT NOT NULL,
    value TEXT,
    audit_id INTEGER
) STRICT;

CREATE INDEX code_shadow_writes_agent
    ON code_shadow_writes (agent_id, created_at);

CREATE INDEX code_shadow_writes_invocation
    ON code_shadow_writes (invocation_id);

CREATE TABLE code_stale_outputs (
    agent_id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    keys TEXT NOT NULL,
    reported_at TEXT NOT NULL,
    cleared_at TEXT,
    recheck_attempt TEXT
) STRICT;

CREATE TABLE "code_invocations" (
    invocation_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    mode TEXT NOT NULL,
    commit_sha TEXT,
    dirty INTEGER CHECK (dirty IN (0, 1)),
    build TEXT,
    worker_id TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    wall_ms REAL NOT NULL,
    cpu_ms REAL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'invalid', 'failed')),
    failure TEXT CHECK (failure IN (
        'exception', 'limit', 'invalid_result', 'start', 'cancelled',
        'outputs', 'missing_output', 'ha_unavailable'
    )),
    limit_name TEXT,
    fingerprint TEXT,
    error TEXT,
    validation_errors TEXT,
    result TEXT,
    outputs TEXT,
    attention TEXT,
    log TEXT,
    warnings TEXT,
    stdout TEXT NOT NULL DEFAULT '',
    stderr TEXT NOT NULL DEFAULT '',
    stdout_bytes INTEGER NOT NULL DEFAULT 0,
    stderr_bytes INTEGER NOT NULL DEFAULT 0,
    output_cut INTEGER NOT NULL DEFAULT 0 CHECK (output_cut IN (0, 1))
) STRICT;

CREATE INDEX code_invocations_agent ON code_invocations (agent_id, started_at);

CREATE INDEX code_invocations_fingerprint
    ON code_invocations (agent_id, fingerprint)
    WHERE fingerprint IS NOT NULL;

CREATE TABLE code_goal_outcomes (
    id INTEGER PRIMARY KEY,
    invocation_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    kind TEXT NOT NULL
        CHECK (kind IN ('accepted', 'rejected', 'failed', 'steer', 'all_good')),
    at TEXT NOT NULL
);

CREATE INDEX code_goal_outcomes_invocation
    ON code_goal_outcomes (invocation_id);

CREATE INDEX code_goal_outcomes_model
    ON code_goal_outcomes (model, at);

CREATE TABLE code_fingerprints (
    agent_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    attempt_at TEXT,
    attempt_turn INTEGER,
    adopted_at TEXT,
    failed_turn INTEGER,
    blocked_at TEXT,
    blocked_count INTEGER NOT NULL DEFAULT 0,
    last_at TEXT NOT NULL, attempt_code TEXT, failed_code TEXT, shown_count INTEGER NOT NULL DEFAULT 0, shown_at TEXT,
    PRIMARY KEY (agent_id, fingerprint)
) STRICT;

CREATE TABLE code_wakes (
    agent_id TEXT PRIMARY KEY,
    pending TEXT NOT NULL DEFAULT '{}',
    dirty_since TEXT,
    schedule_checked_at TEXT,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE code_turns (
    id INTEGER PRIMARY KEY,
    agent_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    reasons TEXT NOT NULL,
    wake TEXT NOT NULL,
    status TEXT NOT NULL
        CHECK (status IN ('running', 'ok', 'failed', 'interrupted')),
    reloaded INTEGER NOT NULL DEFAULT 0,
    error TEXT
, reply TEXT, history_commit TEXT, request_id TEXT, context_tokens INTEGER, context_limit INTEGER, context_resolved INTEGER, number INTEGER) STRICT;

CREATE INDEX code_turns_agent ON code_turns (agent_id, started_at);

CREATE INDEX code_turns_agent_id ON code_turns (agent_id, id);

CREATE UNIQUE INDEX code_turns_agent_number ON code_turns (agent_id, number);

CREATE TABLE code_turn_tool_calls (
    invocation_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    tool_call_id TEXT,
    tool TEXT NOT NULL,
    arguments TEXT NOT NULL,
    ok INTEGER NOT NULL CHECK (ok IN (0, 1)),
    error_code TEXT,
    result TEXT NOT NULL,
    result_chars INTEGER NOT NULL,
    cut INTEGER NOT NULL CHECK (cut IN (0, 1)),
    PRIMARY KEY (invocation_id, seq)
) STRICT;

CREATE TABLE code_turn_chats (
    chat_invocation_id TEXT NOT NULL,
    turn_id INTEGER NOT NULL REFERENCES code_turns (id),
    PRIMARY KEY (chat_invocation_id, turn_id)
) STRICT, WITHOUT ROWID;

CREATE INDEX code_turn_chats_turn ON code_turn_chats (turn_id);

INSERT OR IGNORE INTO app_settings (key, value, updated_at)
SELECT key, value, updated_at FROM code_settings_backup;

DELETE FROM app_settings WHERE key = 'machine.record_retention';

DROP TABLE code_settings_backup;

DELETE FROM schema_migrations WHERE version = 20261222231504;

COMMIT;
