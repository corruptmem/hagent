-- TASK-210.39: the records of the egress proxy (design-machine section 10).
--
-- machine_egress holds the web requests of the machines.
--   at        the start of the request; of the first one for count > 1
--   refused   1 when a rule of the proxy stopped the request
--   host      a checked name or IP address; NULL for a request that the proxy
--             could not read, and for the rest of the hosts of a busy minute
--   sent      the bytes from the machine to the host
--   received  the bytes from the host to the machine
--   count     the number of requests in this row
-- No row has a path, a query or a header.
--
-- machine_egress_days holds the bytes of each agent for a budget day, for the
-- daily limit. It stays correct when rows of machine_egress go.
--
-- Cost: two new tables. No row of another table changes.

CREATE TABLE machine_egress (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL,
    at TEXT NOT NULL,
    result TEXT NOT NULL,
    refused INTEGER NOT NULL,
    host TEXT,
    port INTEGER,
    sent INTEGER NOT NULL,
    received INTEGER NOT NULL,
    count INTEGER NOT NULL DEFAULT 1
) STRICT;

CREATE INDEX machine_egress_agent ON machine_egress (agent_id, refused, id);
CREATE INDEX machine_egress_at ON machine_egress (at);

CREATE TABLE machine_egress_days (
    agent_id TEXT NOT NULL,
    day TEXT NOT NULL,
    sent INTEGER NOT NULL,
    received INTEGER NOT NULL,
    PRIMARY KEY (agent_id, day)
) STRICT;
