-- The backtest status time_limit (task-38 review, design section 10.8).
--
-- A backtest of a python rule stops at its time budget and ends with the
-- status time_limit. SQLite cannot change a CHECK constraint, so this
-- migration builds rule_backtests again with the new status.
--
-- rule_backtest_cases refers to rule_backtests with ON DELETE CASCADE. A
-- DROP of rule_backtests would delete every case, so the cases move to a
-- plain copy first, and come back after the rebuild.

CREATE TABLE rule_backtest_cases_copy AS SELECT * FROM rule_backtest_cases;
DROP TABLE rule_backtest_cases;

CREATE TABLE rule_backtests_new (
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
) STRICT;

INSERT INTO rule_backtests_new SELECT * FROM rule_backtests;
DROP TABLE rule_backtests;
ALTER TABLE rule_backtests_new RENAME TO rule_backtests;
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
    detail TEXT,
    PRIMARY KEY (backtest_id, seq)
) STRICT;

INSERT INTO rule_backtest_cases SELECT * FROM rule_backtest_cases_copy;
DROP TABLE rule_backtest_cases_copy;
