-- TASK-301: what the app remembers about the use of the limits of a machine.
--
-- machine_resources holds one row for each machine.
--   started_at      the run of the machine that the peaks belong to
--   *_peak          the highest use in bytes, or in processes, that the app read
--   kills_unsent    the memory kills that no message told yet
--   kills_since     the time from which the untold kills count
--   kills_last_at   the time at which the app saw the last kill
--   kills_sent_at   the time of the last message about kills
--   kills_gap       the seconds before the next message
--   check_from, check_to
--                   the machine stopped before the host confirmed its last count.
--                   A kill between these times can miss in the count.
--   check_tried_at  the first time that the app asked the journal about them
--   lost            JSON: the services that the journal named. No message told it yet
--
-- machine_resource_warnings holds one row for each resource near its limit.
--   high     1 after the warning, until the use is low again
--   seen     the number of high reads in a row
--   sent_at  the time of the last warning
--
-- machine_inbox.agent_only is 1 for an item that the operator does not see: the app has
-- its facts only from the machine.
--
-- Cost: two new tables and a new column with a constant default. No row changes.

ALTER TABLE machine_inbox ADD COLUMN agent_only INTEGER NOT NULL DEFAULT 0
    CHECK (agent_only IN (0, 1));

CREATE TABLE machine_resources (
    agent_id TEXT PRIMARY KEY,
    started_at TEXT,
    memory_peak INTEGER,
    disk_peak INTEGER,
    processes_peak INTEGER,
    kills_unsent INTEGER NOT NULL DEFAULT 0,
    kills_since TEXT,
    kills_last_at TEXT,
    kills_sent_at TEXT,
    kills_gap INTEGER NOT NULL DEFAULT 0,
    check_from TEXT,
    check_to TEXT,
    check_tried_at TEXT,
    lost TEXT
) STRICT;

CREATE TABLE machine_resource_warnings (
    agent_id TEXT NOT NULL,
    resource TEXT NOT NULL CHECK (resource IN ('memory', 'disk', 'processes')),
    high INTEGER NOT NULL DEFAULT 0,
    seen INTEGER NOT NULL DEFAULT 0,
    sent_at TEXT,
    PRIMARY KEY (agent_id, resource)
) STRICT;
