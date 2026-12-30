-- TASK-293.12: the spend that a provider reports for each budget day.
--
-- spent_pusd: the change of the total of the provider in this day.
-- total_usage_pusd: the last total that the app read in this day.
-- account: a hash of the key. Another key starts a new count.
-- since: NULL when the change starts at the start of the day, else the time of the read
-- from which it counts.
--
-- The release before this migration does not read the table. No revert file is needed.
CREATE TABLE provider_spend (
    provider TEXT NOT NULL,
    budget_day TEXT NOT NULL,
    spent_pusd INTEGER NOT NULL CHECK (spent_pusd >= 0),
    total_usage_pusd INTEGER NOT NULL CHECK (total_usage_pusd >= 0),
    account TEXT NOT NULL,
    read_at TEXT NOT NULL,
    since TEXT,
    PRIMARY KEY (provider, budget_day)
) STRICT;
