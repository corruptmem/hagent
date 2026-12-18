-- Revert migration 20261218224337_drop_pipeline (TASK-255.3).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. app/README.md ("How to revert a migration") gives
-- the steps. Run it with sqlite3 -bail, so that an error stops it.
--
-- The older release needs the tables of the pipeline harness: it does not
-- start without them. This file builds them again, empty, with the
-- constraints, indexes and triggers of the older release. It puts back the
-- settings of the pipeline harness from pipeline_settings_backup (where
-- the setting has no row), drops the backup table and removes the row of
-- the migration in schema_migrations.
--
-- Limit: the rows of the dropped tables are gone. A pipeline agent of the
-- older release starts with no rules, no history and no turns.

BEGIN;

CREATE TABLE "rules" (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    position INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('draft', 'active', 'shadow', 'off')),
    current_version INTEGER NOT NULL,
    latest_version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
) STRICT;

CREATE INDEX rules_agent ON rules (agent_id, deleted_at, position);

CREATE TABLE rule_versions (
    rule_id TEXT NOT NULL REFERENCES rules (id),
    version INTEGER NOT NULL,
    spec TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (rule_id, version)
) STRICT;

CREATE TABLE rule_stats (
    rule_id TEXT NOT NULL REFERENCES rules (id),
    version INTEGER NOT NULL,
    matched INTEGER NOT NULL DEFAULT 0,
    answered INTEGER NOT NULL DEFAULT 0,
    declined INTEGER NOT NULL DEFAULT 0,
    cache_hits INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0,
    cost_pusd INTEGER NOT NULL DEFAULT 0,
    last_used_at TEXT,
    last_error TEXT,
    last_error_at TEXT,
    last_decline TEXT,
    last_decline_at TEXT,
    PRIMARY KEY (rule_id, version),
    FOREIGN KEY (rule_id, version) REFERENCES rule_versions (rule_id, version)
) STRICT;

CREATE TABLE "rule_backtests" (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    agent_version INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'running', 'ok', 'budget', 'time_limit', 'failed', 'cancelled'
    )),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    since TEXT NOT NULL,
    until TEXT NOT NULL,
    max_cases INTEGER,
    candidates INTEGER NOT NULL DEFAULT 0,
    matched INTEGER NOT NULL DEFAULT 0,
    no_match INTEGER NOT NULL DEFAULT 0,
    compared INTEGER NOT NULL DEFAULT 0,
    agreed INTEGER NOT NULL DEFAULT 0,
    disagreed INTEGER NOT NULL DEFAULT 0,
    declined INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    live_decisions INTEGER NOT NULL DEFAULT 0,
    replayed_decisions INTEGER NOT NULL DEFAULT 0,
    cost_pusd INTEGER NOT NULL DEFAULT 0,
    error TEXT
, answered INTEGER NOT NULL DEFAULT 0) STRICT;

CREATE INDEX rule_backtests_rule ON rule_backtests (rule_id, version, started_at);

CREATE TABLE rule_backtest_cases (
    backtest_id TEXT NOT NULL REFERENCES rule_backtests (id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    invocation_id TEXT NOT NULL,
    invocation_at TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN (
        'agreed', 'disagreed', 'no_match', 'declined', 'error', 'skipped'
    )),
    decision TEXT CHECK (decision IN ('replayed', 'live')),
    rule_result TEXT,
    agent_result TEXT,
    writes TEXT,
    detail TEXT, seen TEXT,
    PRIMARY KEY (backtest_id, seq)
) STRICT;

CREATE TABLE rule_trials (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    invocation_id TEXT NOT NULL,
    turn_id TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN (
        'running', 'agreed', 'disagreed', 'error', 'budget', 'cancelled'
    )),
    rule_result TEXT,
    agent_result TEXT,
    detail TEXT,
    cost_pusd INTEGER NOT NULL DEFAULT 0
) STRICT;

CREATE INDEX rule_trials_invocation ON rule_trials (invocation_id);

CREATE INDEX rule_trials_rule ON rule_trials (rule_id, version, created_at);

CREATE TABLE rule_shadow_runs (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    invocation_id TEXT NOT NULL,
    turn_id TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN (
        'running', 'agreed', 'disagreed', 'no_match', 'declined', 'error',
        'skipped', 'budget', 'cancelled'
    )),
    rule_result TEXT,
    agent_result TEXT,
    writes TEXT,
    detail TEXT,
    cost_pusd INTEGER NOT NULL DEFAULT 0
) STRICT;

CREATE INDEX rule_shadow_runs_agent ON rule_shadow_runs (agent_id, created_at);

CREATE INDEX rule_shadow_runs_rule ON rule_shadow_runs (rule_id, version, created_at);

CREATE TABLE turns (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    agent_version INTEGER NOT NULL,
    invocation_id TEXT,
    source TEXT NOT NULL,
    source_key TEXT NOT NULL,
    conversation_id TEXT,
    dry_run INTEGER NOT NULL CHECK (dry_run IN (0, 1)),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL
        CHECK (status IN ('running', 'ok', 'stopped', 'failed', 'cancelled')),
    stop_reason TEXT,
    error TEXT,
    input TEXT NOT NULL,
    instructions_sha256 TEXT NOT NULL,
    prompt TEXT NOT NULL,
    result TEXT,
    messages TEXT,
    requests INTEGER NOT NULL DEFAULT 0,
    tool_calls INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0, epoch INTEGER, history_seq INTEGER,
    FOREIGN KEY (agent_id, agent_version)
        REFERENCES agent_versions (agent_id, version)
) STRICT;

CREATE INDEX turns_agent_source ON turns (agent_id, source_key, started_at);

CREATE INDEX turns_agent_started ON turns (agent_id, started_at);

CREATE INDEX turns_invocation ON turns (invocation_id);

CREATE TABLE turn_tool_calls (
    turn_id TEXT NOT NULL REFERENCES turns (id) ON DELETE CASCADE,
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
    audit_id INTEGER,
    PRIMARY KEY (turn_id, seq)
) STRICT;

CREATE TABLE "turn_compactions" (
    id INTEGER PRIMARY KEY,
    turn_id TEXT NOT NULL REFERENCES turns (id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (
        kind IN ('tool_result_cut', 'in_turn', 'epoch', 'main_file_request')
    ),
    detail TEXT NOT NULL,
    summary TEXT
) STRICT;

CREATE INDEX turn_compactions_turn ON turn_compactions (turn_id);

CREATE TABLE history_epochs (
    agent_id TEXT NOT NULL REFERENCES agents (id),
    epoch INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    reasons TEXT NOT NULL,
    agent_version INTEGER NOT NULL,
    previous_version INTEGER,
    instructions_sha256 TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    parts TEXT NOT NULL,
    base TEXT NOT NULL,
    state TEXT NOT NULL,
    summary TEXT,
    summary_model TEXT,
    summary_error TEXT, review TEXT, trace_turn_id TEXT, replays_off INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (agent_id, epoch)
) STRICT;

CREATE TABLE history_entries (
    agent_id TEXT NOT NULL REFERENCES agents (id),
    seq INTEGER NOT NULL,
    epoch INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('turn', 'update', 'summary', 'message')),
    turn_id TEXT,
    source TEXT,
    conversation_id TEXT,
    text TEXT NOT NULL, reasoning TEXT,
    PRIMARY KEY (agent_id, seq),
    FOREIGN KEY (agent_id, epoch) REFERENCES history_epochs (agent_id, epoch)
) STRICT;

CREATE INDEX history_entries_epoch ON history_entries (agent_id, epoch, seq);

CREATE INDEX history_entries_turn ON history_entries (turn_id);

CREATE TABLE pipeline_versions (
    agent_id TEXT NOT NULL REFERENCES agents (id),
    version INTEGER NOT NULL CHECK (version >= 1),
    config TEXT NOT NULL,
    reason TEXT NOT NULL,
    author TEXT NOT NULL,
    created_at TEXT NOT NULL, changes INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (agent_id, version)
) STRICT;

CREATE TABLE pipeline_rollbacks (
    id INTEGER PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    watched_version INTEGER NOT NULL,
    first_version INTEGER NOT NULL,
    target_version INTEGER NOT NULL,
    new_version INTEGER,
    outcome TEXT NOT NULL CHECK (outcome IN ('rolled_back', 'blocked')),
    reason TEXT NOT NULL,
    metrics TEXT NOT NULL,
    created_at TEXT NOT NULL,
    notified_at TEXT,
    notified_invocation TEXT
) STRICT;

CREATE INDEX pipeline_rollbacks_agent ON pipeline_rollbacks (agent_id, watched_version);

CREATE TABLE "manage_changes" (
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

CREATE INDEX manage_changes_actor ON manage_changes (actor_agent_id, changed_at);

CREATE INDEX manage_changes_target ON manage_changes (target_kind, target_id);

INSERT OR IGNORE INTO app_settings (key, value, updated_at)
SELECT key, value, updated_at FROM pipeline_settings_backup;

DROP TABLE pipeline_settings_backup;

DELETE FROM schema_migrations WHERE version = 20261218224337;

COMMIT;
