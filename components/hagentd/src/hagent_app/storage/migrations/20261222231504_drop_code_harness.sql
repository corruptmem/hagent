-- TASK-255.4: the app runs no code agents. This migration removes the
-- tables of the code harness from the store.
--
-- The tables: the wakes, turns, chats and tool calls of the maintenance
-- turns; the failure fingerprints; the verdicts of the goal checks; the
-- invocation records of the handler; the stale outputs; the would-be writes
-- of the shadow mode; the declarations and the input values of agent.toml;
-- the Python environments; the guarded changes and the events of the brain
-- repositories; the marks of the old retention; and the user IDs of the
-- sandbox. No code of this release reads them.
--
-- No row of a machine agent is in these tables. The posts and pins of
-- machine agents are in code_chat_posts, code_pins and code_pin_replies,
-- and these tables stay.
--
-- Steps:
--
-- 1. Copy the settings of the code harness (the scoped names code.<name>)
--    and sandbox_memory_guard to code_settings_backup, then delete them.
-- 2. The retention of the audit and chat rows is now a setting of the
--    machine harness, machine.record_retention. It takes the stored values
--    of code.code_retention: turn_days becomes chat_days, and
--    turns_per_agent becomes chats_per_agent.
-- 3. Set code_read on the permitted reads that are older than this column,
--    so that the retention deletes them by its normal rule. The old
--    retention found them with code_retention_legacy.
-- 4. Drop the tables, the child tables first. Their indexes go with them.
--
-- The file keeps no copy of the dropped rows. A stored agent of the kind
-- code stays in agents and agent_versions. The app does not load it
-- (agents/store.py).
--
-- Cost: SQLite moves the pages of the dropped tables to the free list. The
-- file does not get smaller until a VACUUM.
--
-- The release before this migration needs the dropped tables: it does not
-- start without them. The file storage/revert/20261222231504_drop_code_harness.sql
-- builds them again, empty (app/README.md, "How to revert a migration").

CREATE TABLE IF NOT EXISTS code_settings_backup (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

INSERT OR REPLACE INTO code_settings_backup (key, value, updated_at)
SELECT key, value, updated_at FROM app_settings
WHERE key LIKE 'code.%' OR key = 'sandbox_memory_guard';

-- json_patch leaves out each field that is null or missing.
INSERT OR IGNORE INTO app_settings (key, value, updated_at)
SELECT
    'machine.record_retention',
    json_patch('{}', json_object(
        'audit_read_days', json_extract(value, '$.audit_read_days'),
        'audit_reads_per_agent', json_extract(value, '$.audit_reads_per_agent'),
        'chat_days', json_extract(value, '$.turn_days'),
        'chats_per_agent', json_extract(value, '$.turns_per_agent')
    )),
    updated_at
FROM app_settings
WHERE key = 'code.code_retention' AND json_type(value) = 'object';

DELETE FROM app_settings
WHERE key LIKE 'code.%' OR key = 'sandbox_memory_guard';

UPDATE tool_audit SET code_read = 1
WHERE id >= (SELECT next_id FROM code_retention_legacy WHERE id = 1)
    AND id <= (SELECT through FROM code_retention_legacy WHERE id = 1)
    AND origin = 'code'
    AND code_read = 0
    AND decision = 'allowed'
    AND tool IN (
        'ha.admin_read', 'ha.find_entities', 'ha.get_history',
        'ha.get_state', 'ha.get_statistics', 'knowledge.list',
        'knowledge.read', 'knowledge.search', 'llm.ask', 'llm.decide',
        'llm.list_models', 'logs.errors', 'logs.invocations', 'logs.read',
        'peer.list', 'self.list_pins'
    );

DROP TABLE IF EXISTS code_turn_chats;
DROP TABLE IF EXISTS code_turn_tool_calls;
DROP TABLE IF EXISTS code_turns;
DROP TABLE IF EXISTS code_wakes;
DROP TABLE IF EXISTS code_fingerprints;
DROP TABLE IF EXISTS code_goal_outcomes;
DROP TABLE IF EXISTS code_invocations;
DROP TABLE IF EXISTS code_stale_outputs;
DROP TABLE IF EXISTS code_shadow_writes;
DROP TABLE IF EXISTS code_input_values;
DROP TABLE IF EXISTS code_declarations;
DROP TABLE IF EXISTS code_envs;
DROP TABLE IF EXISTS code_guarded_changes;
DROP TABLE IF EXISTS code_repo_events;
DROP TABLE IF EXISTS code_retention;
DROP TABLE IF EXISTS code_retention_legacy;
DROP TABLE IF EXISTS sandbox_uids;
