-- TASK-293.12: the spend that a provider reports for each budget day.
--
-- spent_pusd: the change of the total of the provider in the time of this row.
-- recorded_pusd: the cost of the calls that the app recorded in the same time.
-- Both are NULL while the row has only one read.
-- total_usage_pusd, last_call_id: the last total that the app read, and the last row of
-- provider_calls at this read.
-- account: a hash of the key. Another key starts new totals.
-- since, read_at: the start and the end of the time.
--
-- The release before this migration does not read the table. No revert file is needed.
CREATE TABLE provider_spend (
    provider TEXT NOT NULL,
    budget_day TEXT NOT NULL,
    spent_pusd INTEGER CHECK (spent_pusd >= 0),
    recorded_pusd INTEGER,
    total_usage_pusd INTEGER NOT NULL CHECK (total_usage_pusd >= 0),
    last_call_id INTEGER NOT NULL,
    account TEXT NOT NULL,
    read_at TEXT NOT NULL,
    since TEXT NOT NULL,
    PRIMARY KEY (provider, budget_day),
    CHECK ((spent_pusd IS NULL) = (recorded_pusd IS NULL))
) STRICT;
