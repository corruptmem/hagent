-- Rule simulation: the state shadow, shadow runs and backtest coverage
-- (task-42, design sections 10.1, 10.7 and 10.9).
--
-- A shadow rule runs on live invocations next to the agent turn. It never
-- answers and never writes. SQLite cannot change a CHECK constraint, so
-- this migration builds rules again with the new state.
--
-- rule_versions and rule_stats refer to rules, and rule_stats refers to
-- rule_versions. A DROP of rules with these references fails, so the two
-- tables move to plain copies first, and come back after the rebuild. The
-- copies use column lists, because migration 1130 added columns to
-- rule_stats.

CREATE TABLE rule_versions_copy AS
    SELECT rule_id, version, spec, created_at FROM rule_versions;
CREATE TABLE rule_stats_copy AS
    SELECT rule_id, version, matched, answered, declined, cache_hits, errors,
        cost_pusd, last_used_at, last_error, last_error_at, last_decline,
        last_decline_at
    FROM rule_stats;
DROP TABLE rule_stats;
DROP TABLE rule_versions;

CREATE TABLE rules_new (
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

INSERT INTO rules_new (id, agent_id, position, state, current_version,
    latest_version, created_at, updated_at, deleted_at)
SELECT id, agent_id, position, state, current_version, latest_version,
    created_at, updated_at, deleted_at
FROM rules;
DROP TABLE rules;
ALTER TABLE rules_new RENAME TO rules;
CREATE INDEX rules_agent ON rules (agent_id, deleted_at, position);

CREATE TABLE rule_versions (
    rule_id TEXT NOT NULL REFERENCES rules (id),
    version INTEGER NOT NULL,
    spec TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (rule_id, version)
) STRICT;

INSERT INTO rule_versions (rule_id, version, spec, created_at)
SELECT rule_id, version, spec, created_at FROM rule_versions_copy;
DROP TABLE rule_versions_copy;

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

INSERT INTO rule_stats (rule_id, version, matched, answered, declined,
    cache_hits, errors, cost_pusd, last_used_at, last_error, last_error_at,
    last_decline, last_decline_at)
SELECT rule_id, version, matched, answered, declined, cache_hits, errors,
    cost_pusd, last_used_at, last_error, last_error_at, last_decline,
    last_decline_at
FROM rule_stats_copy;
DROP TABLE rule_stats_copy;

-- rule_shadow_runs holds one row for each shadow run: one shadow rule
-- version against one live invocation that an agent turn answered. The
-- status is the outcome of the dry-run evaluation (as a backtest case),
-- or budget or cancelled. writes lists the service calls that the rule
-- would make. The runtime never sends them.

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

CREATE INDEX rule_shadow_runs_rule ON rule_shadow_runs (rule_id, version, created_at);
CREATE INDEX rule_shadow_runs_agent ON rule_shadow_runs (agent_id, created_at);

-- Backtest coverage (design section 10.7): answered counts the matched
-- cases that gave a rule result. seen holds, for a sample of the cases
-- that did not match, the values that the match template saw.

ALTER TABLE rule_backtests ADD COLUMN answered INTEGER NOT NULL DEFAULT 0;
ALTER TABLE rule_backtest_cases ADD COLUMN seen TEXT;
