-- TASK-255.3: the app runs no pipeline agents. This migration removes the
-- tables of the pipeline harness from the store.
--
-- The tables: the rules and their versions, statistics, backtests, trials
-- and shadow runs; the pipeline turns with their tool calls and
-- compactions; the agent history (entries and epochs); the pipeline
-- versions and rollbacks; and the changes of the manage tools. No code of
-- this release reads them.
--
-- Steps:
--
-- 1. Copy the settings of the pipeline harness (the scoped names
--    pipeline.<name>) to pipeline_settings_backup, then delete them.
-- 2. Drop the tables, the child tables first. Their indexes go with them.
--
-- The file keeps no copy of the dropped rows: the turns of a pipeline agent
-- can fill many GB (TASK-219). A stored agent of the kind pipeline stays in
-- agents and agent_versions. The app does not load it (agents/store.py).
-- The table pipeline_prune stays: the prune of the rows of deleted agents
-- (agents/retention.py) keeps its state in it.
--
-- Cost: SQLite moves the pages of the dropped tables to the free list. The
-- file does not get smaller until a VACUUM. A large pipeline history makes
-- the first start of this release slower.
--
-- The release before this migration needs the dropped tables: it does not
-- start without them. The file storage/revert/20261218224337_drop_pipeline.sql builds
-- them again, empty (app/README.md, "How to revert a migration").

CREATE TABLE IF NOT EXISTS pipeline_settings_backup (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

INSERT OR REPLACE INTO pipeline_settings_backup (key, value, updated_at)
SELECT key, value, updated_at FROM app_settings WHERE key LIKE 'pipeline.%';

DELETE FROM app_settings WHERE key LIKE 'pipeline.%';

-- Migration 1300 left a notice for the pipeline component, which logged it
-- once and deleted it. No component reads it now. The revert does not
-- restore it.
DELETE FROM app_info WHERE key = 'migration_1300_unused_review_models';

DROP TABLE IF EXISTS manage_changes;
DROP TABLE IF EXISTS pipeline_rollbacks;
DROP TABLE IF EXISTS pipeline_versions;
DROP TABLE IF EXISTS history_entries;
DROP TABLE IF EXISTS history_epochs;
DROP TABLE IF EXISTS turn_compactions;
DROP TABLE IF EXISTS turn_tool_calls;
DROP TABLE IF EXISTS turns;
DROP TABLE IF EXISTS rule_shadow_runs;
DROP TABLE IF EXISTS rule_trials;
DROP TABLE IF EXISTS rule_backtest_cases;
DROP TABLE IF EXISTS rule_backtests;
DROP TABLE IF EXISTS rule_stats;
DROP TABLE IF EXISTS rule_versions;
DROP TABLE IF EXISTS rules;
