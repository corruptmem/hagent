-- Task-66.8.1: the wake reasons and the conversation turns of code agents
-- (design-code-first 11.1, 12 and 13).
--
-- A wake reason is a cause for a conversation turn: schedule, error,
-- invalid_result, attention, commit_reminder, request_decision or chat.
-- The app merges the wake reasons of one agent into one pending wake.
--
-- code_wakes holds one row for each code agent with a pending wake or a
-- dirty tree. pending is the merged pending wake (JSON object; '{}' when
-- empty). dirty_since is the first time that the 15-minute check saw a
-- dirty tree, or NULL for a clean tree. schedule_checked_at is the time of
-- the last check of the [wake] schedule.
--
-- code_turns holds one row for each turn. reasons lists the wake reason
-- kinds of the turn (JSON array). wake holds the merged wake of the turn
-- (JSON object). status is 'running', 'ok', 'failed' or 'interrupted' (the
-- app stopped during the turn). reloaded is 1 when the turn ended with a
-- reload point. The rate limits count these rows.
--
-- code_fingerprints holds the fix attempts of each failure fingerprint. A
-- row starts at the first fix attempt, not at the first failure, and each
-- agent keeps at most 200 rows (the blocked rows and the open attempts
-- stay). failed_attempts counts the failed fix attempts. attempt_at is the
-- time of the last reload point that a turn made after it handled the
-- fingerprint, and attempt_turn is that turn: the same fingerprint from the
-- reload itself (an import error, an invalid agent.toml, a restored
-- protected file) after this time fails the attempt. adopted_at is the time
-- when the new worker of that reload took over: the same fingerprint from an
-- invocation that started after this time fails the attempt. An attempt
-- with no such failure for turns.fix_quiet_hours after adopted_at ends as
-- a success: the row goes. A row with no open attempt and no failure for
-- that time goes too. failed_turn is the turn of the last failed
-- attempt, so that one turn fails at most one attempt. blocked_at is set
-- when the last fix attempt failed: the app then starts no error turn for
-- the fingerprint. blocked_count counts the failures since the block.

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
) STRICT;

CREATE INDEX code_turns_agent ON code_turns (agent_id, started_at);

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
    last_at TEXT NOT NULL,
    PRIMARY KEY (agent_id, fingerprint)
) STRICT;
