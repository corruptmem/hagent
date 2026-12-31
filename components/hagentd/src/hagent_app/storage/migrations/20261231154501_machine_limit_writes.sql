-- TASK-301: the limits that a person approved and that Incus does not have yet.
--
-- One row for each limit of a machine. The decision writes it in its transaction,
-- and the app deletes it when Incus has the value. So a fault of Incus or a stop of
-- the app loses no decision.
--
-- definition is the limit in the definition after the decision. When a person
-- changes the definition later, the row does not count any more.
--
-- Cost: one new table. No row of another table changes.

CREATE TABLE machine_limit_writes (
    agent_id TEXT NOT NULL,
    field TEXT NOT NULL CHECK (field IN (
        'memory_mib', 'disk_gib', 'cpus', 'processes'
    )),
    value REAL NOT NULL,
    definition REAL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (agent_id, field)
) STRICT;
