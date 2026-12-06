-- TASK-169: the cost of a failed provider call. cost_source gets two
-- values: 'refused' (the provider refused the request before it processed
-- it, cost 0) and 'estimated' (the call ran with no known usage, so the
-- cost is an estimate). SQLite cannot change a CHECK constraint, so this
-- file builds the table again with the same columns and indexes. The rows
-- stay as they are.

CREATE TABLE provider_calls_new (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    budget_day TEXT NOT NULL,
    agent_id TEXT,
    provider TEXT NOT NULL,
    call_type TEXT NOT NULL CHECK (call_type IN ('chat', 'decision', 'embedding')),
    model TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'error')),
    error TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    -- The cost that counts against the budgets.
    cost_pusd INTEGER NOT NULL DEFAULT 0,
    cost_source TEXT NOT NULL CHECK (cost_source IN (
        'provider', 'price_table', 'reserved', 'estimated', 'refused', 'none'
    )),
    -- The cost from the price table, and the cost that the provider reported.
    computed_cost_pusd INTEGER,
    provider_cost_pusd INTEGER,
    -- (provider - computed) / computed, when both exist.
    drift REAL,
    price_source TEXT,
    price_version TEXT,
    reserved_pusd INTEGER NOT NULL DEFAULT 0,
    cache_lifetime TEXT,
    cache_lifetime_sent INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    purpose TEXT,
    input_rate_pusd INTEGER,
    cache_read_rate_pusd INTEGER,
    cache_write_rate_pusd INTEGER,
    output_rate_pusd INTEGER,
    invocation_id TEXT,
    reasoning_effort TEXT,
    reasoning_effort_sent INTEGER NOT NULL DEFAULT 0,
    request_id TEXT,
    stream_stats TEXT
) STRICT;

INSERT INTO provider_calls_new (
    id, started_at, finished_at, budget_day, agent_id, provider, call_type,
    model, status, error, input_tokens, cache_read_tokens, cache_write_tokens,
    output_tokens, cost_pusd, cost_source, computed_cost_pusd,
    provider_cost_pusd, drift, price_source, price_version, reserved_pusd,
    cache_lifetime, cache_lifetime_sent, reasoning_tokens, purpose,
    input_rate_pusd, cache_read_rate_pusd, cache_write_rate_pusd,
    output_rate_pusd, invocation_id, reasoning_effort, reasoning_effort_sent,
    request_id, stream_stats
)
SELECT
    id, started_at, finished_at, budget_day, agent_id, provider, call_type,
    model, status, error, input_tokens, cache_read_tokens, cache_write_tokens,
    output_tokens, cost_pusd, cost_source, computed_cost_pusd,
    provider_cost_pusd, drift, price_source, price_version, reserved_pusd,
    cache_lifetime, cache_lifetime_sent, reasoning_tokens, purpose,
    input_rate_pusd, cache_read_rate_pusd, cache_write_rate_pusd,
    output_rate_pusd, invocation_id, reasoning_effort, reasoning_effort_sent,
    request_id, stream_stats
FROM provider_calls;

DROP TABLE provider_calls;

ALTER TABLE provider_calls_new RENAME TO provider_calls;

CREATE INDEX provider_calls_day ON provider_calls (budget_day, agent_id);
CREATE INDEX provider_calls_invocation ON provider_calls (invocation_id);
